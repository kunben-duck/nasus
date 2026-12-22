"""Exercise registered actions and dynamic scheduling against SQLite and a disposable HTTP server."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import Mock, patch

from apps.api.app.personal import (controller_actions, controller_plan, cycle_execution, cycle_intent,
                                   cycle_reviews, cycle_service, cycle_store as store, skill_registry)
from apps.api.app.personal.design import Case
from apps.api.app.personal.storage import Conflict, Workspace, insert_case, new_id, project_id


class Fixture(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.server.calls.append((self.command, self.path))
        if self.server.pause:
            pause, self.server.pause = self.server.pause, None
            pause()
        self.send_response(404 if self.path == self.server.failure else 200)
        page = self.path == "/page"
        self.send_header("Content-Type", "text/html" if page else "application/json")
        self.end_headers()
        self.wfile.write(b'<link rel=icon href="data:,"><h2>Ready</h2>' if page else b'{"build":"b1"}')

    do_POST = do_GET


class ExecutionTests(unittest.TestCase):
    def setUp(self):
        self.ws = Workspace(Path(self.enterContext(TemporaryDirectory())))
        self.worker = cycle_service.CycleService(self.ws)
        self.target = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), Fixture))
        self.target.calls, self.target.failure, self.target.pause = [], "", None
        Thread(target=self.target.serve_forever, args=(0.02,), daemon=True).start()
        self.addCleanup(self.target.shutdown)
        with self.ws.transaction(write=True) as db:
            self.pid = project_id(db, "调度")
            for name in ("first", "second", "third"):
                db.execute("INSERT INTO designs(id,project_id,requirement,status) VALUES(?,?,'验证页面','ready')",
                           (name, self.pid))
                db.execute("INSERT INTO points(id,design_id,title,criteria) VALUES(?,?,'结果','[]')", (name, name))
                content = Case(title=name, precondition="", steps=[dict(action="打开页面", expected="页面显示“Ready”")])
                cid = insert_case(db, name, content, number=name)
                db.execute("UPDATE revisions SET confirmed=1 WHERE case_id=?", (cid,))
            self.cases = {c["number"]: c for c in store.candidates(db, self.pid)}

    def create(self, *, write=False, review=False, planned=True, page=False, **options):
        bindings = []
        for name in ("first", "second", "third"):
            method = "POST" if write and name == "first" else "GET"
            steps = [dict(method=method, path="/" + name, status=200)]
            if page and name == "first":
                steps = [dict(method="UI", action="open", path="/page"),
                         dict(method="UI", action="expect_text", selector="h2", value="Ready")]
            refs = {k: self.cases[name][k] for k in ("case_id", "revision", "design_revision")}
            bindings.append(dict(steps=steps, **refs))
        command = store.Start(title="测试", environment="本机", build="b1", auto_regress=False, auto_bug=True,
                              origin=f"http://127.0.0.1:{self.target.server_port}", parallel_review=False,
                              authorized=True, allow_writes=write, browser_authorized=page, cases=bindings, **options)
        with self.ws.transaction(write=True) as db:
            cycle = store.new(db, self.pid, command)
            if planned:
                # Start at the physical execution boundary. The design and case
                # snapshots above are already reviewed, so no chat model is needed.
                cycle.update(_skills=skill_registry.snapshot(db, self.pid), parallel_review=review,
                             entry_path="/page", delegation=dict(stage="execution", include_code=False,
                                 design_id="first", design_revision=1, requirement="验证页面", answers=[],
                                 summary="已审", criteria=["验证页面"], review="已审", questions=[],
                                 reused=3, generated=0, risks=[], code_summary=""))
                for case in cycle["cases"]:
                    case.update(auto_ui=case["steps"][0]["method"] == "UI", reused=True, basis="验证页面")
                    if case["auto_ui"]:
                        case.update(steps=cycle_intent.plan(case["content"], "/page"), plan_source="local")
                controller_plan.initialize(cycle)
            store.save(db, cycle)
            self.cid = cycle["id"]
        self.invoke = self.enterContext(patch.object(controller_plan, "invoke", wraps=controller_plan.invoke))
        self.next_batch = self.enterContext(patch.object(controller_plan, "next_batch", wraps=controller_plan.next_batch))
        self.begin = self.enterContext(patch.object(controller_plan, "begin_batch", wraps=controller_plan.begin_batch))

    def read(self):
        with self.ws.transaction() as db:
            return store.get(db, self.pid, self.cid)

    def action(self, name):
        command = store.Action(action=name, revision=self.read()["revision"])
        self.worker.dispatch(self.pid, command, new_id(), self.cid)

    @property
    def skills(self):
        return [call.args[1] for call in self.invoke.call_args_list]

    @property
    def batches(self):
        return [[c["number"] for c in call.args[1]] for call in self.begin.call_args_list]

    def states(self):
        return {t["id"]: t["status"] for t in controller_plan.plan(self.read())["tasks"]}

    def run_once(self, expected):
        self.assertTrue(self.worker.run_next())
        current = self.read()
        self.assertEqual(current["status"], expected, current["runs"][-1]["error"])
        self.assertFalse(self.worker.run_next())
        return current

    def test_observed_failure_changes_next_batch_and_final_skills_see_persisted_results(self):
        self.create(review=True)
        self.target.failure = "/first"
        def review(*_):
            self.assertEqual(self.states()["review-results"], "running")
            return ["复核完成"]
        with patch.object(cycle_reviews, "review", side_effect=review):
            current = self.run_once("waiting_fix")
        self.assertEqual(self.target.calls, [("GET", "/first"), ("GET", "/second"), ("GET", "/third")])
        self.assertEqual(self.batches, [["first"], ["second"], ["third"]])
        self.assertEqual(current["runs"][-1]["notes"], ["复核完成"])
        self.assertEqual(self.skills, ["api-testing", "evidence-review"] * 3
                         + ["parallel-review", "defect-analysis", "test-report"])
        states = self.states()
        self.assertEqual(states.pop("case-1"), "failed")
        self.assertEqual(states["check-case-1"], "done")
        self.assertEqual(set(states.values()), {"done"})
        self.assertEqual(len(current["issues"]), 1)
        self.assertEqual(current["runs"][-1]["report"]["failed"], 1)
        self.assertEqual(self.next_batch.call_count, 4)

    def test_pause_during_write_records_observation_and_resume_never_replays_it(self):
        self.create(write=True)
        statuses = []
        def pause():
            statuses.append(self.states()["case-1"])
            self.action("pause")
        self.target.pause = pause
        first = self.run_once("paused")
        self.assertEqual(statuses, ["running"])
        self.assertEqual(self.states()["case-1"], "done")
        self.assertFalse(first["_active"])
        self.assertEqual(self.states()["defects"], "pending")
        self.action("resume")
        final = self.run_once("awaiting_signoff")
        self.assertEqual(self.target.calls, [("POST", "/first"), ("GET", "/second"), ("GET", "/third")])
        self.assertEqual(len(final["runs"]), 1)
        self.assertEqual(len({r["case_id"] for r in final["runs"][-1]["results"]}), 3)
        self.assertEqual(set(self.states().values()), {"done"})

    def test_duplicate_result_selection_stops_instead_of_repeating_a_request(self):
        self.create(write=True)
        self.next_batch.side_effect = lambda c: c["cases"][:1]
        current = self.run_once("blocked")
        self.assertEqual(self.target.calls, [("POST", "/first")])
        self.assertEqual(self.next_batch.call_count, 2)
        self.assertIn("调度", current["runs"][-1]["error"])
        self.assertEqual(current["runs"][-1]["report"]["unverified"], 2)

    def test_empty_incomplete_duplicate_foreign_or_concurrent_write_batch_is_rejected(self):
        self.create(write=True)
        current = self.read()
        a, b, c = current["cases"]
        for batch, workers in (([], 3), ([a, a], 3), ([a, b], 3), ([b, c], 1), ([{"case_id": "foreign"}], 3)):
            with self.subTest(batch=batch), self.assertRaises(Conflict):
                self.next_batch.side_effect = [batch]
                cycle_execution._planned_batch(current, workers)
        self.assertFalse(self.target.calls)

    def test_build_error_skips_reviews_and_still_finalizes_the_report(self):
        self.create(review=True, build_path="/build")
        self.target.failure = "/build"
        current = self.run_once("blocked")
        self.assertEqual(self.target.calls, [("GET", "/build")])
        self.assertTrue(current["runs"][-1]["error"])
        self.assertEqual(self.states()["review-results"], "skipped")
        self.assertEqual(self.states()["case-1"], "unverified")
        self.assertEqual(self.skills, ["defect-analysis", "test-report"])
        self.next_batch.assert_not_called()

    def test_legacy_runs_use_original_batches_without_controller(self):
        self.create(planned=False)
        self.run_once("awaiting_signoff")
        self.assertCountEqual(self.target.calls, [("GET", "/" + k) for k in self.cases])
        self.next_batch.assert_not_called()
        self.invoke.assert_not_called()

    def test_login_bound_actions_use_only_the_authorized_session(self):
        self.create()
        current = self.read()
        current.update(login_required=True, entry_path="/page")
        self.worker.logins = Mock()
        case = dict(auto_ui=True)
        with self.assertRaises(Conflict):
            controller_actions.run_ui(self.worker, current, case, self.fail, self.fail)
        current["browser_authorized"] = True
        controller_actions.run_ui(self.worker, current, case, self.fail, self.fail)
        controller_actions.run_http(self.worker, current, current["cases"][0], self.fail, self.fail)
        self.assertEqual(self.worker.logins.execute_ui.call_args.args[1]["entry_path"], "/page")
        self.assertNotIn("entry_path", case)
        self.worker.logins.execute_http.assert_called_once()
        with self.assertRaises(Conflict):
            controller_actions.run_http(self.worker, current, {"steps": [{"method": "POST"}]}, self.fail, self.fail)
        self.worker.logins.execute_http.assert_called_once()
        self.assertFalse(self.target.calls)

    @unittest.skipUnless(os.environ.get("NASUS_PERSONAL_CHROMIUM"), "Requires local Chromium")
    def test_browser_and_api_have_distinct_registered_actions(self):
        self.create(page=True)
        self.run_once("awaiting_signoff")
        self.assertEqual(self.target.calls[0], ("GET", "/page"))
        self.assertCountEqual(self.target.calls[1:], [("GET", "/second"), ("GET", "/third")])
        self.assertEqual(self.batches, [["first"], ["second", "third"]])
        self.assertEqual(self.skills[:2], ["ui-automation", "evidence-review"])
        self.assertEqual(self.skills.count("api-testing"), 2)
        self.assertEqual(set(self.states().values()), {"done"})
