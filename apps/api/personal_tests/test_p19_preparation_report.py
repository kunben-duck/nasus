"""Offline checks for diagnostic snapshots, permissions and unchanged release gates."""
import unittest

from apps.api.app.personal import (batch_report, cycle_quality, cycle_store, delegate_store, preparation_report)
from apps.api.app.personal.storage import Conflict
from apps.api.personal_tests import test_delegate_p14 as fixture
from apps.api.personal_tests import test_p18_grant as grant
from apps.api.personal_tests.test_p16_isolation import DRAFT


class PreparationReport(unittest.TestCase):
    def setUp(self):
        self.flow = grant.GrantFlow()
        self.addCleanup(self.flow.doCleanups)
        self.flow.setUp()
        self.plan, self.f = self.flow.plan, self.flow.f

    def blocked(self):
        self.plan.rules = [fixture.READ, "根据上述查询的结果上传文件，标题保持不变。"]
        self.plan.start()
        return self.f.run_once("blocked")

    def test_stop_freezes_diagnosis_but_never_counts_or_signs_a_run(self):
        cycle = self.blocked()
        report = cycle["preparation_report"]
        self.assertTrue(report["current"])
        self.assertEqual((report["direct"], report["dependent"]), (1, 1))
        self.assertIn("直接受限 1 项，连带影响 1 项", report["markdown"])
        self.assertIn("AC-002 | AC-001", report["markdown"])
        self.assertIn("本轮未执行用例，不能准出", report["markdown"])
        self.assertEqual(cycle["runs"][-1]["id"], report["run_id"])
        self.assertFalse(cycle["runs"][-1]["report"])
        self.assertFalse(cycle["runs"][-1]["results"])
        self.assertFalse(cycle["issues"])
        self.assertFalse(cycle["signature"])
        self.assertFalse(batch_report.item({}, cycle, "")["report_id"])
        self.assertEqual(self.f.read()["preparation_report"], report)
        with self.assertRaises(Conflict):
            self.f.action("sign", name="测试", note="确认", report_id=report["run_id"])
        with self.assertRaises(Conflict):
            cycle_quality.render_report(cycle, cycle["runs"][-1])
        self.f.visit.assert_not_called()

    def test_legacy_stop_reads_without_reexecution_and_no_progress_cannot_reset_design(self):
        self.blocked()
        with self.f.ws.transaction(write=True) as db:
            old = cycle_store.get(db, self.f.pid, self.f.id)
            old.pop("_preparation_report")
            old["delegation"].pop("recovery_exhausted", None)
            old.pop("_authorization", None)
            cycle_store.save(db, old)
        calls = len(self.f.calls)
        cycle = self.f.read()
        self.assertTrue(cycle["preparation_report"]["current"])
        self.assertEqual(cycle["revision"], old["revision"])
        self.f.action("retry")
        queued = self.f.read()
        self.assertEqual(queued["status"], "queued")
        self.assertEqual(queued["delegation"]["stage"], "planning")
        self.assertEqual(queued["delegation"]["acceptance"], cycle["delegation"]["acceptance"])
        self.assertEqual(queued["delegation"]["strategies"], cycle["delegation"]["strategies"])
        self.assertFalse(queued["allow_writes"])
        self.assertEqual(queued["preparation_report"], dict(cycle["preparation_report"], current=False))
        stopped = self.f.run_once("blocked")
        self.assertTrue(stopped["delegation"]["recovery_exhausted"])
        self.assertEqual(stopped["delegation"]["strategies"], cycle["delegation"]["strategies"])
        self.assertIn("不会重复请求模型", stopped["preparation_report"]["markdown"])
        with self.assertRaises(Conflict):
            self.f.action("retry")
        self.assertEqual(len(self.f.calls), calls)
        self.f.visit.assert_not_called()

    def test_regrant_preserves_history_and_subsequent_run_can_report(self):
        self.plan.rules = [DRAFT, "模拟断网后，网络指示器显示离线。"]

        def hook(phase, user, result):
            self.plan.hook(phase, user, result)
            if phase == "planning":
                result["points"] = [dict(title="草稿验证", source="AC-001")]

        self.f.hook = hook
        self.plan.start()
        initial = self.f.run_once("blocked")
        self.assertTrue(initial["can_grant_writes"])
        report = initial["preparation_report"]
        self.assertIn("补充写入授权", report["next_step"])
        self.assertNotIn(DRAFT, report["markdown"])
        self.assertNotIn(initial["origin"], report["markdown"])
        self.flow.authorize(initial)
        subsequent = self.f.run_once("blocked")
        self.assertEqual(subsequent["preparation_report"], dict(report, current=False))
        self.assertFalse(subsequent["runs"][0]["report"]["eligible"])
        self.assertEqual(subsequent["runs"][0]["report"]["passed"], 1)
        self.assertEqual(self.f.visit.call_count, 1)

    def test_five_scenes_have_unique_counts_and_escape_text_for_export(self):
        self.plan.start(allow_writes=True)
        with self.f.ws.transaction(write=True) as db:
            cycle = cycle_store.get(db, self.f.pid, self.f.id)
            rows = []
            for i, parents in enumerate([[], [], [1, 2], [3], [3]], 1):
                rows.append(dict(id=f"AC-{i:03d}", rule="发送对话内容 hidden-payload",
                                 code="dependency_blocked" if parents else "shared_target", access="write",
                                 status="dependent" if parents else "blocked", depends_on=[f"AC-{j:03d}" for j in parents],
                                 reason=f"目标 {i} | <script>\n分隔", suggestion="![x](file://test)"))
            cycle["delegation"].update(scenarios=rows, stage="planning")
            cycle["_work"].update(context={"history": [], "code_summary": ""}, design_stop="无可执行场景")
            delegate_store.block(db, cycle, "无可执行场景")
        report = self.f.read()["preparation_report"]
        self.assertEqual((report["direct"], report["dependent"]), (2, 3))
        self.assertIn("补充独立会话准备授权", report["next_step"])
        text = report["markdown"]
        self.assertIn("Agent 写入已授权 · 独立会话准备未授权", text)
        self.assertIn("AC-003、AC-004、AC-005", text)
        self.assertNotIn("hidden-payload", text)
        self.assertNotIn("<script>", text)
        self.assertNotIn("![x]", text)
        self.assertIn(r"\| &lt;script&gt; 分隔", text)

    def test_partial_execution_or_unknown_response_has_no_current_diagnostic(self):
        self.plan.rules = [fixture.READ, fixture.UPLOAD]
        self.plan.start()
        partial = self.f.run_once("blocked")
        self.assertIn("report", partial["runs"][-1])
        self.assertNotIn("preparation_report", partial)
        self.assertFalse(preparation_report.stopped(partial))

        self.plan.start()
        with self.f.ws.transaction(write=True) as db:
            cycle = cycle_store.get(db, self.f.pid, self.f.id)
            delegate_store.block(db, cycle, "上次模型调用结果未知", unknown=True)
        self.assertNotIn("preparation_report", self.f.read())
