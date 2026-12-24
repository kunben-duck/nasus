"""P18 consent through real SQLite checkpoints, model transport and controller tasks."""
import unittest
from unittest.mock import patch

from apps.api.app.personal import cycle_events, cycle_runner, cycle_store, delegate_checks, delegate_store
from apps.api.app.personal.storage import Conflict, new_id
from apps.api.personal_tests import test_delegate_p14 as fixture
from apps.api.personal_tests.test_p16_isolation import DRAFT


class GrantFlow(unittest.TestCase):
    def setUp(self):
        self.plan = fixture.StrategyFlow()
        self.addCleanup(self.plan.doCleanups)
        self.plan.setUp()
        self.f = self.plan.f
        self.plan.rules = [fixture.READ, DRAFT]

    def scope(self, detail, **options):
        d = detail["delegation"]
        return dict(confirm=True, origin=detail["origin"], entry_path=detail["entry_path"], build=detail["build"],
                    design_id=d["design_id"], design_revision=d["design_revision"], run_id=detail["runs"][-1]["id"],
                    prepare_sessions=True) | options

    def authorize(self, detail, **options):
        self.f.action("grant_writes", write_scope=self.scope(detail, **options))

    def test_scope_and_revision_pins_confirm_and_receipt(self):
        f = self.f
        self.plan.start()
        before = f.read()
        self.assertTrue(before["can_grant_writes"])
        for change in (dict(confirm=False), dict(design_id="other"), dict(design_revision=2),
                       dict(entry_path="/other"), dict(origin="https://other.example"), dict(build="different"),
                       dict(run_id="old")):
            with self.subTest(change=change), self.assertRaises(Conflict):
                self.authorize(before, **change)
        with self.assertRaises(Conflict):
            f.action("grant_writes", write_scope=self.scope(before), note="允许其他操作")
        with self.assertRaises(Conflict):
            f.action("pause", write_scope=self.scope(before))
        command = cycle_store.Action(action="grant_writes", revision=before["revision"], write_scope=self.scope(before))
        key = new_id()
        first = f.service.dispatch(f.pid, command, key, f.id)
        self.assertEqual(first, f.service.dispatch(f.pid, command, key, f.id))
        with self.assertRaises(Conflict):
            f.service.dispatch(f.pid, command, new_id(), f.id)
        detail = f.read()
        self.assertTrue(detail["allow_writes"] and detail["prepare_sessions"])
        self.assertNotIn("can_grant_writes", detail)
        with f.ws.transaction() as db:
            events = cycle_events.events(db, f.id)
            defaults = delegate_store.defaults(db, f.pid)
        self.assertEqual(sum(e["label"] == "补充写入授权" and e["kind"] == "activity.completed" for e in events), 1)
        self.assertFalse({"allow_writes", "prepare_sessions"} & defaults.keys())
        f.visit.assert_not_called()

    def test_stale_or_signed_requirement_never_accepts_authorization(self):
        f = self.f
        self.plan.start()
        before = f.read()
        with f.ws.transaction(write=True) as db:
            db.execute("UPDATE designs SET revision=2 WHERE id='req'")
        self.assertNotIn("can_grant_writes", f.read())
        with self.assertRaises(Conflict):
            self.authorize(before)
        self.assertFalse(f.read()["allow_writes"])

    def test_session_preparation_never_granted_implicitly(self):
        with self.assertRaises(Conflict):
            self.plan.start(prepare_sessions=True)
        self.plan.start(allow_writes=True)
        self.assertFalse(self.f.read()["prepare_sessions"])
        with self.assertRaises(Conflict):
            self.authorize(self.f.read(), prepare_sessions=False)
        self.authorize(self.f.read())
        self.assertTrue(self.f.read()["prepare_sessions"])

    def test_partial_execution_restores_only_matching_reads_without_replay(self):
        f = self.f
        self.plan.start()
        previous = f.run_once("blocked")
        self.assertTrue(previous.get("can_grant_writes"), previous["delegation"])
        initial = previous["runs"][0]
        self.assertFalse(initial["report"]["eligible"])
        self.assertEqual(f.visit.call_count, 1)
        self.authorize(previous, prepare_sessions=False)
        detail = f.run_once("awaiting_signoff")
        self.assertEqual(detail["id"], previous["id"])
        self.assertFalse(detail["prepare_sessions"])
        self.assertEqual(detail["runs"][0], initial)
        completed = detail["runs"][-1]
        self.assertEqual(completed["read_source_run"], initial["id"])
        self.assertEqual(completed["results"][0]["source_run_id"], initial["id"])
        self.assertEqual(completed["results"][0]["case_id"], initial["results"][0]["case_id"])
        self.assertTrue(completed["report"]["eligible"])
        self.assertIn("沿用只读证据 · 运行 " + initial["id"], completed["report"]["markdown"])
        self.assertEqual([a.args[1].method for a in f.visit.call_args_list], ["GET", "POST"])
        self.assertEqual(f.calls.count("analysis"), 1)
        self.assertEqual(f.calls.count("planning"), 1)
        with self.assertRaises(Conflict):
            self.authorize(detail)
        f.action("sign", name="复核人", note="已核对", report_id=completed["report"]["id"])
        with self.assertRaises(Conflict):
            self.authorize(f.read())

    def test_altered_source_read_evidence_prevents_signoff(self):
        f = self.f
        self.plan.start()
        self.authorize(f.run_once("blocked"))
        result = f.run_once("awaiting_signoff")
        with f.ws.transaction(write=True) as db:
            cycle = cycle_store.get(db, f.pid, f.id)
            cycle["runs"][0]["results"][0]["steps"][0]["actual"] = "原运行证据变化"
            cycle_store.save(db, cycle)
        with self.assertRaises(Conflict):
            f.action("sign", name="复核人", note="已核对", report_id=result["runs"][-1]["report"]["id"])

    def test_grant_during_analysis_waits_for_a_safe_checkpoint(self):
        f = self.f

        def hook(phase, user, result):
            self.plan.hook(phase, user, result)
            if phase == "analysis":
                self.authorize(f.read())
                detail = f.read()
                self.assertTrue(detail["write_grant_pending"])
                self.assertFalse(detail["allow_writes"])
                with self.assertRaises(Conflict):
                    self.authorize(detail)
        f.hook = hook
        self.plan.start()
        detail = f.run_once("awaiting_signoff")
        self.assertTrue(detail["allow_writes"])
        self.assertEqual(f.calls.count("analysis"), 1)
        self.assertCountEqual([a.args[1].method for a in f.visit.call_args_list], ["GET", "POST"])

    def test_expired_login_requires_rebinding_before_supplemental_work(self):
        f = self.f
        # Bind login at launch. Expire the mock window after the first read.
        def authorized_read(cycle, case, progress):
            self.assertEqual(cycle["_login_id"], "expired")
            return cycle_runner.execute(cycle["origin"], case, progress)

        with patch.object(f.service.logins, "require"), \
                patch.object(f.service.logins, "execute_http", side_effect=authorized_read):
            self.plan.start(login_id="expired")
            previous = f.run_once("blocked")
        self.authorize(f.read())
        waiting = f.read()
        self.assertEqual((waiting["status"], waiting["login_resume"]), ("waiting_login", "queued"))
        self.assertEqual(waiting["runs"][0], previous["runs"][0])
        self.assertFalse(f.service.run_next())
        self.assertEqual(f.visit.call_count, 1)
        with self.assertRaises(Conflict):
            f.action("reauth", login_id="expired", confirm_repeat=True)
        with patch.object(f.service.logins, "require") as require:
            f.action("reauth", login_id="new-window", confirm_repeat=True)
            require.assert_called_once_with(f.pid, previous["origin"], "new-window")
        self.assertEqual(f.read()["status"], "queued")

    def test_partial_read_then_grant_with_a_remaining_unrelated_gap(self):
        self.plan.rules += ["模拟断网后，网络指示器显示离线。"]
        f = self.f
        self.plan.start()
        first = f.run_once("blocked")
        self.authorize(first)
        detail = f.run_once("blocked")
        self.assertEqual(detail["delegation"]["stage"], "execution", detail["delegation"]["issue"])
        self.assertEqual([a.args[1].method for a in f.visit.call_args_list], ["GET", "POST"])
        self.assertEqual([i["status"] for i in detail["runs"][-1]["report"]["coverage"]],
                         ["passed", "passed", "unverified"])

    def test_grant_during_admission_rechecks_dependencies_before_publication(self):
        f, compile_case = self.f, delegate_checks.compile_case

        def during_compile(ws, cycle, *args, **kwargs):
            if not cycle["allow_writes"]:
                self.authorize(f.read())
                self.assertFalse(f.read()["allow_writes"])
            return compile_case(ws, cycle, *args, **kwargs)

        self.plan.start()
        with patch.object(delegate_checks, "compile_case", side_effect=during_compile):
            detail = f.run_once("awaiting_signoff")
        self.assertEqual(len(detail["runs"]), 1)
        self.assertEqual(f.calls.count("analysis"), 1)
        self.assertCountEqual([a.args[1].method for a in f.visit.call_args_list], ["GET", "POST"])
        with f.ws.transaction() as db:
            events = cycle_events.events(db, f.id)
        self.assertEqual(sum(e["label"] == "场景依赖分析" and e["kind"] == "activity.completed" for e in events), 2)

    def test_incomplete_read_evidence_never_activates_a_pending_grant(self):
        f = self.f

        def request(*_args):
            self.authorize(f.read())
            return "unverified", "未获得有效的测试证据"

        f.visit.side_effect = request
        self.plan.start()
        result = f.run_once("blocked")
        self.assertFalse(result["allow_writes"])
        self.assertNotIn("write_grant_pending", result)
        self.assertNotIn("can_grant_writes", result)
        self.assertEqual(f.visit.call_count, 1)
        self.assertEqual(len(result["runs"]), 1)

    def test_grant_during_read_closes_the_old_run_before_any_write(self):
        f = self.f

        def request(*_args):
            if f.visit.call_count == 1:
                self.authorize(f.read())
                self.assertTrue(f.read()["write_grant_pending"])
                self.assertFalse(f.read()["allow_writes"])
            return "passed", "HTTP 200"
        f.visit.side_effect = request
        self.plan.start()
        self.assertTrue(f.service.run_next())
        waiting = f.read()
        self.assertEqual(waiting["status"], "queued", waiting["delegation"])
        self.assertEqual(f.visit.call_count, 1)
        self.assertTrue(waiting["runs"][0]["report"])
        f.run_once("awaiting_signoff")
        self.assertEqual([a.args[1].method for a in f.visit.call_args_list], ["GET", "POST"])

    def test_all_blocked_write_grant_reuses_accepted_rules_and_original_run(self):
        self.plan.rules = [DRAFT, "模拟断网后，网络指示器显示离线。"]
        f = self.f

        def hook(phase, user, result):
            self.plan.hook(phase, user, result)
            if phase == "planning":
                result["points"] = [dict(title="草稿验证", source="AC-001")]
        f.hook = hook
        self.plan.start()
        before = f.run_once("blocked")
        self.assertTrue(before.get("can_grant_writes"), before["delegation"])
        self.assertFalse(before["cases"])
        self.authorize(before)
        detail = f.run_once("blocked")
        self.assertEqual(detail["id"], before["id"])
        self.assertEqual(detail["runs"][0]["id"], before["runs"][0]["id"])
        self.assertEqual(f.calls.count("analysis"), 1)
        self.assertEqual([a.args[1].method for a in f.visit.call_args_list], ["POST"])
        self.assertFalse(detail["runs"][0]["report"]["eligible"])
        with self.assertRaises(Conflict):
            self.authorize(detail)
