"""Verified UI strategies survive retries and restarts, without saving page data."""
from concurrent.futures import ThreadPoolExecutor
from time import monotonic
import unittest
from unittest.mock import patch

from apps.api.app.personal import cycle_store, cycle_ui_runner
from apps.api.app.personal.cycle_experience import Experience
from apps.api.app.personal.storage import Workspace
from apps.api.personal_tests import test_delegate_flow
from apps.api.personal_tests.test_p19_dialogue import BRIEF


class ExperienceTests(unittest.TestCase):
    def setUp(self):
        self.f = f = test_delegate_flow.DelegationTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.addCleanup(f.service.logins.close)
        self.ws = f.ws
        self.scope = dict(project_id=f.pid, origin="https://private.example", entry_path="/private/#/home",
                          environment="private-environment", delegation={}, _template={"url": "private-url"})

    def test_local_enumeration_and_project_scope_survive_restart(self):
        learned = Experience.load(self.ws, self.scope)
        learned.remember("new", "custom")
        learned.remember("option", "private-business-text")
        learned.remember("private-selector", "attribute")
        learned.remember("composer", "blank")
        self.assertEqual(learned.preferred("new"), "")
        self.assertEqual(Experience.load(self.ws, self.scope).preferred("new"), "")
        learned.save(self.ws)

        reopened = Workspace(self.ws.path.parent)
        self.assertEqual(Experience.load(reopened, self.scope).preferred("new"), "custom")
        for diff in (dict(project_id=self.f.other), dict(origin="https://other.example"),
                     dict(environment="second"), dict(entry_path="/different"), dict(_template=None)):
            with self.subTest(diff=diff):
                other = Experience.load(reopened, self.scope | diff)
                self.assertEqual(other.preferred("new"), "")
        with reopened.transaction() as db:
            row, = db.execute("SELECT * FROM ui_experience")
        self.assertEqual((row["kind"], row["strategy"]), ("new", "custom"))
        self.assertNotIn("private", str(dict(row)))

    def test_parallel_updates_and_relearning_keep_other_controls(self):
        first, second = (Experience.load(self.ws, self.scope) for _ in range(2))
        first.remember("new", "role")
        second.remember("composer", "attribute")
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(lambda e: e.save(self.ws), [first, second]))
        third = Experience.load(self.ws, self.scope)
        self.assertEqual((third.preferred("new"), third.preferred("composer")), ("role", "attribute"))
        third.remember("new", "blank")
        third.save(self.ws)
        updated = Experience.load(self.ws, self.scope)
        self.assertEqual((updated.preferred("new"), updated.preferred("composer")), ("blank", "attribute"))

    def test_unavailable_store_and_corrupt_preferences_are_ignored(self):
        learned = Experience.load(self.ws, self.scope)
        learned.remember("title", "attribute")
        learned.save(self.ws)
        with self.ws.transaction(write=True) as db:
            db.execute("UPDATE ui_experience SET strategy='invalid-selector'")
        self.assertFalse(Experience.load(self.ws, self.scope).preferred("title"))
        with self.ws.transaction(write=True) as db:
            db.execute("DROP TABLE ui_experience")
        learned.save(self.ws)
        self.assertFalse(Experience.load(self.ws, self.scope).preferred("title"))

    def _exercise(self, *, remember=True, login=False, incomplete=False):
        f = self.f
        with self.ws.transaction(write=True) as db:
            db.execute("UPDATE designs SET requirement=? WHERE id='req'", (BRIEF,))
        self.enterContext(patch.object(f.service.logins, "require"))
        f.start(allow_writes=True, prepare_sessions=True, remember=remember, login_id="temporary" if login else "")
        retry = False
        reused = []

        def execute(origin, case, progress, *, allow_writes=True, **_):
            start = monotonic()
            if login:
                origin = origin["origin"]
            _, steps = cycle_ui_runner._validate_case(origin, case, allow_writes)
            experience = case["_ui_experience"]
            if retry and remember:
                # A later case may already see the first one's corrected preference.
                reused.append(experience.preferred("new"))
            else:
                self.assertEqual(experience.preferred("new"), "")
            experience.remember("new", "testid" if retry else "role")
            if not retry:
                experience.remember("composer", "semantic")
            status = "passed" if retry else "unverified"
            if incomplete and not retry:
                # A nominal pass with missing assertion evidence must not train future tasks.
                steps, status = steps[:-1], "passed"
            return cycle_ui_runner._result(case, [
                cycle_ui_runner._evidence(step, i, status if i == len(steps) else "passed", "测试", start)
                for i, step in enumerate(steps, 1)], start)

        if login:
            self.enterContext(patch.object(f.service.logins, "execute_ui", side_effect=execute))
        else:
            self.enterContext(patch.object(cycle_ui_runner, "execute", side_effect=execute))
        initial = f.run_once("blocked")
        self.assertNotIn("_ui_experience", str(initial))
        with self.ws.transaction() as db:
            cycle = cycle_store.get(db, f.pid, f.id)
            self.assertFalse(db.execute("SELECT * FROM ui_experience").fetchall())
        # A prior success from another cycle can be reused on an authorized retry.
        prior = Experience.load(self.ws, cycle)
        prior.remember("new", "role")
        prior.save(self.ws)
        retry = True
        f.action("retry")
        done = f.run_once("awaiting_signoff")
        self.assertEqual(done["runs"][-1]["report"]["passed"], 2)
        if remember:
            self.assertIn("role", reused)
            self.assertTrue(set(reused) <= {"role", "testid"})
        self.assertNotIn("_ui_experience", str(done))
        with self.ws.transaction() as db:
            rows = db.execute("SELECT kind,strategy FROM ui_experience").fetchall()
        self.assertEqual(dict(rows), {"new": "testid"} if remember else {})

    def test_anonymous_case_only_learns_a_verified_retry(self):
        self._exercise()

    def test_confirmed_login_only_learns_a_verified_retry(self):
        self._exercise(login=True)

    def test_missing_assertion_evidence_never_trains_a_preference(self):
        self._exercise(incomplete=True)

    def test_delegation_honors_project_memory_opt_out(self):
        self._exercise(remember=False)
