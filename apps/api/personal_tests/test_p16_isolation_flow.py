"""Exercise partitioning, independent review, execution and release using local test doubles."""
import unittest

from apps.api.app.personal import cycle_events, provider
from apps.api.app.personal.storage import Conflict
from apps.api.personal_tests import test_delegate_p14 as fixture
from apps.api.personal_tests.test_p16_isolation import DRAFT

GAP = fixture.UPLOAD.replace(".xlsx", ".unsupported")


class PartialWriteFlow(unittest.TestCase):
    def setUp(self):
        self.flow = fixture.StrategyFlow()
        self.addCleanup(self.flow.doCleanups)
        self.flow.setUp()
        self.flow.rules = [fixture.READ, DRAFT, GAP]
        self.flow.explanation = "当前无法生成这种格式的测试文件。"
        self.f = self.flow.f
        self.f.hook = self.propose

    def propose(self, phase, user, data):
        self.flow.hook(phase, user, data)
        if phase == "planning":
            data["points"].append(dict(title="创建草稿", source=DRAFT))

    def test_authorized_write_reviewed_before_execution_and_missing_case_blocks_release(self):
        self.flow.start(allow_writes=True)
        result = self.f.run_once("blocked")
        d, run = result["delegation"], result["runs"][0]
        self.assertEqual(self.f.calls.count("review"), 1)
        self.assertEqual([c["basis"] for c in result["cases"]], [fixture.READ, DRAFT])
        self.assertEqual([s["status"] for s in d["scenarios"]], ["ready", "ready", "blocked"])
        self.assertEqual([s["access"] for s in d["scenarios"][:2]], ["read", "write"])
        self.assertEqual(d["scenarios"][1]["execution_status"], "passed")
        self.assertTrue(d["scenarios"][2]["reason"] and d["scenarios"][2]["suggestion"])
        attempts = [call.args[1] for call in self.f.visit.call_args_list]
        self.assertEqual([s.method for s in attempts], ["GET", "POST"])
        self.assertEqual((attempts[1].path, attempts[1].body), ("/draft", {"name": "nasus"}))
        self.assertIn("逐条", run["plan"]["strategy"])
        report = run["report"]
        self.assertFalse(report["eligible"])
        self.assertEqual([c["status"] for c in report["coverage"]], ["passed", "passed", "unverified"])
        self.assertIn(d["scenarios"][2]["reason"], report["markdown"])
        with self.assertRaises(Conflict):
            self.f.action("sign", name="测试", note="覆盖不全", report_id=report["id"])
        with self.f.ws.transaction() as db:
            events = cycle_events.events(db, self.f.id)
        labels = [e["label"] for e in events if e["kind"] == "activity.completed"]
        self.assertIn("独立场景分流", labels)
        self.assertIn("独立用例质量与覆盖复核", labels)

    def test_unavailable_reviewer_never_starts_a_partial_write(self):
        def stop(phase, user, data):
            self.propose(phase, user, data)
            if phase == "review":
                raise provider.ModelError("独立复核结果未知", unknown=True)
        self.f.hook = stop
        self.flow.start(allow_writes=True)
        result = self.f.run_once("blocked")
        self.assertEqual(self.f.calls.count("review"), 1)
        self.assertTrue(result["delegation"]["response_unknown"])
        self.assertFalse(result["cases"])
        self.f.visit.assert_not_called()

    def test_uncertain_write_is_recorded_once_and_never_replayed(self):
        self.f.visit.side_effect = [("passed", "HTTP 200"), ("unverified", "请求已发送，结果未知。")]
        self.flow.start(allow_writes=True)
        result = self.f.run_once("blocked")
        self.assertEqual(self.f.visit.call_count, 2)
        self.assertEqual(result["runs"][0]["results"][1]["status"], "unverified")
        self.assertEqual(result["delegation"]["scenarios"][1]["execution_status"], "blocked")
        self.assertFalse(result["runs"][0]["report"]["eligible"])
        self.assertFalse(result["issues"])
