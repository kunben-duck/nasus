"""Automatic regression must not let a bad watch monopolize the workspace."""
from dataclasses import replace
import time
import unittest
from unittest.mock import patch

from apps.api.app.personal import controller_plan, cycle_service, cycle_store, skill_registry
from apps.api.app.personal.storage import Conflict
from apps.api.personal_tests import test_chat_cycle as fixture


class WatchIsolationTests(unittest.TestCase):
    def setUp(self):
        self.chat = fixture.ChatCycleTests()
        self.addCleanup(self.chat.doCleanups)
        self.chat.setUp()
        self.f = self.chat.f
        self.worker = self.f.service
        self.read_build = self.enterContext(patch.object(cycle_service, "_read_build", return_value="v1"))
        self.f.visit.return_value = ("failed", "状态与预期不符")
        self.old = self.chat.launch(auto_regress=True, build_path="/build")
        self.first = self.f.run_once("waiting_fix")
        self.read_build.reset_mock()

    def upgrade(self, name):
        registry = dict(skill_registry._BY_ID)
        registry[name] = replace(registry[name], version="2.0.0")
        self.enterContext(patch.object(skill_registry, "_BY_ID", registry))
        self.enterContext(patch.object(skill_registry, "_BUILTINS", tuple(registry.values())))

    def other_waiting(self):
        with self.f.ws.transaction(write=True) as db:
            skill_registry.configure(db, self.f.pid, "history-search", version="1.0.0", enabled=False)
        current = self.f.start(build="v1", auto_regress=True, build_path="/build")
        self.f.run_once("waiting_fix")
        with self.f.ws.transaction(write=True) as db:
            # The old watch is due at 0, this one at 1. Both are ready.
            db.execute("UPDATE test_cycles SET next_check=1 WHERE id=?", (current,))
        self.read_build.reset_mock()
        self.read_build.return_value = "v2"
        self.f.visit.return_value = ("passed", "符合预期")
        return current

    def due(self, cid):
        with self.f.ws.transaction() as db:
            return db.execute("SELECT next_check FROM test_cycles WHERE id=?", (cid,)).fetchone()[0]

    def assert_stopped(self):
        self.f.id = self.old
        detail = self.f.read()
        self.assertEqual(detail["status"], "stale")
        self.assertIsNone(self.due(self.old))
        self.assertEqual(detail["build"], "v1")
        self.assertEqual(detail["watch_message"], "")
        self.assertEqual(detail["runs"], self.first["runs"])
        self.assertEqual(detail["issues"], self.first["issues"])
        self.assertIsNone(detail["signature"])
        self.assertFalse(self.first["runs"][0]["report"]["eligible"])
        message = self.chat.original()
        self.assertEqual(message["test_proposal"]["status"], "stale")
        self.assertIn("重新授权", message["content"])
        self.assertNotIn("正在等待新构建", message["content"])
        self.assertNotIn("127.0.0.1", message["content"])
        self.assertFalse(self.worker.run_next())
        with self.assertRaises(Conflict):
            self.f.action("retry")
        with self.assertRaises(Conflict):
            self.f.action("regress", build="v3")
        with self.assertRaises(Conflict):
            self.f.action("sign", name="测试人员", note="已审阅", report_id=self.first["runs"][0]["report"]["id"])
        return detail

    def test_old_action_skill_cannot_starve_an_updated_cycle(self):
        self.upgrade("api-testing")
        current = self.other_waiting()
        self.assertTrue(self.worker.poll_next())
        self.read_build.assert_not_called()
        detail = self.assert_stopped()
        self.assertIn("接口测试", detail["stale_reason"])
        self.assertIn("版本", detail["stale_reason"])
        with self.f.ws.transaction() as db:
            self.assertEqual(cycle_store.get(db, self.f.pid, self.old)["_skills"]["api-testing"], "1.0.0")
        self.assertEqual(self.f.visit.call_count, 2)
        self.assertTrue(self.worker.poll_next())
        self.assertEqual(self.read_build.call_args.args[0]["id"], current)
        self.f.id = current
        result = self.f.run_once("awaiting_signoff")
        self.assertEqual([r["build"] for r in result["runs"]], ["v1", "v2"])
        self.assertEqual(result["issues"][0]["state"], "closed")
        failed, passed = (r["report"] for r in result["runs"])
        self.assertFalse(failed["eligible"])
        self.assertTrue(passed["eligible"])
        with self.assertRaises(Conflict):
            self.f.action("sign", name="测试人员", note="已审阅", report_id=failed["id"])
        self.assertIsNone(self.f.read()["signature"])
        self.assertFalse(self.worker.poll_next())
        self.assertEqual(self.f.visit.call_count, 3)

    def test_evidence_handler_is_required_before_any_probe(self):
        self.upgrade("evidence-review")
        self.assertTrue(self.worker.poll_next())
        self.assertIn("证据复核", self.assert_stopped()["stale_reason"])
        self.read_build.assert_not_called()
        self.assertEqual(self.f.visit.call_count, 1)

    def test_upgrade_of_unused_skill_does_not_invalidate_an_api_regression(self):
        self.upgrade("ui-automation")
        self.read_build.return_value = "v2"
        self.f.visit.return_value = ("passed", "检查通过")
        self.assertTrue(self.worker.poll_next())
        final = self.f.run_once("awaiting_signoff")
        self.assertEqual(final["issues"][0]["state"], "closed")

    def test_late_plan_conflict_keeps_the_initial_run_and_clears_the_old_watch_message(self):
        self.assertTrue(self.worker.poll_next())
        self.assertTrue(self.f.read()["watch_message"])
        with self.f.ws.transaction(write=True) as db:
            db.execute("UPDATE test_cycles SET next_check=0 WHERE id=?", (self.old,))
        self.read_build.return_value = "v2"

        def changed(cycle):
            cycle["runs"][-1]["plan"] = {"tasks": []}
            raise Conflict("测试报告版本已变更，请重新授权测试。")

        with patch.object(controller_plan, "initialize", side_effect=changed):
            self.assertTrue(self.worker.poll_next())
        self.assertIn("测试报告", self.assert_stopped()["stale_reason"])
        self.assertEqual(self.f.visit.call_count, 1)

    def test_unexpected_check_error_defers_only_the_faulty_cycle(self):
        current = self.other_waiting()
        start = time.time()
        with patch.object(cycle_service, "_read_build", side_effect=RuntimeError("internal")), \
                self.assertLogs(cycle_service.LOG, level="ERROR"):
            self.assertTrue(self.worker.poll_next())
        self.assertGreaterEqual(self.due(self.old), start + cycle_service.WATCH_SECONDS)
        self.assertTrue(self.worker.poll_next())
        self.assertEqual(self.read_build.call_args.args[0]["id"], current)
        self.f.run_once("awaiting_signoff")
        self.f.id = self.old
        old = self.f.read()
        self.assertEqual(old["status"], "waiting_fix")
        self.assertIn("重试", old["watch_message"])
        self.assertNotIn("internal", old["watch_message"])
        self.assertEqual(old["runs"], self.first["runs"])
        self.assertFalse(self.worker.poll_next())

    def test_rolled_back_save_cannot_reclaim_the_head_of_the_queue(self):
        current = self.other_waiting()
        start = time.time()
        with patch.object(cycle_store, "save", side_effect=RuntimeError("write failed")), \
                self.assertLogs(cycle_service.LOG, level="ERROR"):
            self.assertTrue(self.worker.poll_next())
        self.assertGreaterEqual(self.due(self.old), start + cycle_service.WATCH_SECONDS)
        self.assertTrue(self.worker.poll_next())
        self.assertEqual(self.read_build.call_args.args[0]["id"], current)
        self.f.run_once("awaiting_signoff")
        self.f.id = self.old
        self.assertEqual(self.f.read()["runs"], self.first["runs"])
        self.assertFalse(self.worker.poll_next())
