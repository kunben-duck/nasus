"""Pure cycle quality rules. No external services, model credentials or workspace."""
from copy import deepcopy
import unittest

from apps.api.app.personal.cycle_quality import issue_action, make_report, reconcile, render_report
from apps.api.app.personal.storage import Conflict


def case(identifier):
    return dict(case_id=identifier, number="TC-" + identifier, revision=2, design_id="REQ-" + identifier,
                design_revision=4, point="回读标题", content={"title": "文章修改"},
                steps=[dict(method="POST", path="/article?label=private-value", status=200, body={"id": 1}),
                       dict(method="GET", path="/article", status=200, field="title", expected="new")])


def result(identifier, status, step=2):
    steps = [dict(index=i, method="POST" if i == 1 else "GET", path="/article", expected="HTTP 200",
                  actual="HTTP 200" if i < step or status == "passed" else "字段缺失",
                  status="passed" if i < step else status, duration_ms=5) for i in range(1, step + 1)]
    return dict(case_id=identifier, status=status, summary="第 2 步检查", steps=steps, duration_ms=10)


class CycleQualityTests(unittest.TestCase):
    def setUp(self):
        self.cycle = dict(id="cycle-A", title="文章标题保存", environment="qa-local", build="b1",
                          auto_bug=True, issues=[], history=[], signature=None, cases=[case("A")], runs=[])

    def run_for(self, build, *results, error=""):
        cycle = self.cycle
        cycle["build"] = build
        run = dict(id="r" + str(len(cycle["runs"]) + 1), build=build, results=list(results),
                   kind="regression" if cycle["runs"] else "initial", priority=[], notes=[], reason="",
                   error=error, report=None, started_at="2026-01-01", finished_at="2026-01-02")
        cycle["runs"].append(run)
        return run

    def finish(self, build, *results, error=""):
        run = self.run_for(build, *results, error=error)
        reconcile(self.cycle, run, "now")
        run["report"] = make_report(self.cycle, run)
        return run

    def action(self, issue, action, **kwargs):
        issue_action(self.cycle, dict(issue_id=issue["id"], action=action, **kwargs), "later")

    def test_duplicate_observations_retained_on_one_issue_reopen_and_owner(self):
        first = self.finish("b1", result("A", "failed"))
        issue, = self.cycle["issues"]
        self.assertEqual(issue["state"], "open")
        self.assertIn("字段缺失", issue["history"][0]["text"])
        self.action(issue, "assign", owner="  张三  ", note="核对回读")
        self.action(issue, "fixed", note="修改完成")
        before = deepcopy(issue)
        reconcile(self.cycle, first, "later")
        self.assertEqual(issue, before)
        self.finish("b2", result("A", "failed"))
        self.assertEqual(issue["state"], "reopened")
        self.assertEqual(issue["owner"], "张三")
        self.assertEqual(len(issue["history"]), 4)
        self.assertFalse(self.finish("b2", result("A", "passed"))["report"]["eligible"])
        self.assertTrue(self.finish("b3", result("A", "passed"))["report"]["eligible"])
        self.assertEqual(issue["state"], "closed")
        self.finish("b4", result("A", "failed"))
        self.assertEqual(issue["state"], "reopened")
        self.assertEqual(len(self.cycle["issues"]), 1)
        self.assertEqual(issue["history"][-1]["build"], "b4")

    def test_only_original_step_closes_even_when_new_step_fails(self):
        self.finish("b1", result("A", "failed", 1))
        second = self.finish("b2", result("A", "failed"))
        first, following = self.cycle["issues"]
        self.assertEqual((first["step"], first["state"]), (1, "closed"))
        self.assertEqual((following["step"], following["state"]), (2, "open"))
        self.assertFalse(second["report"]["eligible"])
        self.finish("b3", result("A", "failed", 1))
        self.assertEqual((first["state"], following["state"]), ("reopened", "open"))
        self.assertIn("尚未验证", following["history"][-1]["text"])

    def test_pending_filing_assignment_and_forbidden_manual_closure(self):
        self.cycle["auto_bug"] = False
        self.finish("b1", result("A", "failed"))
        issue, = self.cycle["issues"]
        self.assertEqual(issue["state"], "pending")
        for action in ("fixed", "assign", "close", "sign"):
            with self.assertRaises(Conflict):
                self.action(issue, action, owner="A")
        self.assertEqual(len(issue["history"]), 1)
        with self.assertRaises(Conflict):
            self.action(dict(id="other"), "file")
        self.action(issue, "file")
        self.assertEqual(issue["state"], "open")
        with self.assertRaises(Conflict):
            self.action(issue, "file")
        with self.assertRaises(Conflict):
            self.action(issue, "assign", owner=" ")
        self.action(issue, "assign", owner="用户甲")
        self.assertEqual(issue["state"], "working")
        self.action(issue, "fixed")
        self.assertEqual(issue["state"], "fixed")
        with self.assertRaises(Conflict):
            self.action(issue, "close")
        self.assertTrue(self.finish("b2", result("A", "passed"))["report"]["eligible"])

    def test_environment_errors_and_unverified_runs_never_open_or_close_bugs(self):
        self.finish("b1", result("A", "unverified", 1))
        self.finish("b2", result("A", "failed"), error="执行后发现构建变化")
        self.assertEqual(self.cycle["issues"], [])
        self.finish("b3", result("A", "failed"))
        issue, = self.cycle["issues"]
        self.action(issue, "fixed")
        self.finish("b4", result("A", "unverified"))
        self.finish("b5", result("A", "passed"), error="环境断开")
        self.cycle["stale_reason"] = "用例已更新"
        frozen = self.finish("b6", result("A", "passed"))
        self.assertFalse(frozen["report"]["eligible"])
        self.assertEqual(issue["state"], "fixed")
        self.assertIn("用例已更新", frozen["report"]["markdown"])

    def test_incomplete_or_superseded_runs_do_not_certify_or_change_issues(self):
        first = self.run_for("b1", result("A", "passed"))
        first["finished_at"] = ""
        self.assertFalse(make_report(self.cycle, first)["eligible"])
        first["results"] = [result("A", "failed")]
        reconcile(self.cycle, first, "before completion")
        self.assertFalse(self.cycle["issues"])
        first["finished_at"] = "2026-01-02"
        self.finish("b1", result("A", "passed"))
        reconcile(self.cycle, first, "late receipt")
        self.assertFalse(self.cycle["issues"])
        first["results"] = [result("A", "passed")]
        self.assertFalse(make_report(self.cycle, first)["eligible"])

    def test_scope_missing_duplicate_mismatched_or_extra_evidence_blocks_release(self):
        self.cycle["cases"].append(case("B"))
        passed = result("A", "passed")
        report = self.finish("b1", passed)["report"]
        self.assertEqual((report["total"], report["passed"], report["unverified"]), (2, 1, 1))
        self.assertIn("50.0%", report["markdown"])
        self.assertIn("TC-B", report["markdown"])
        second = result("B", "passed")
        invalid = deepcopy(second)
        invalid["steps"][1]["path"] = "/other"
        for rows in ([passed, second, second], [passed, invalid], [passed, result("B", "passed", 1)],
                     [passed, second, result("outside", "passed")]):
            report = self.finish("b2", *rows)["report"]
            self.assertEqual(report["total"], 2)
            self.assertFalse(report["eligible"])
            self.assertEqual(report["passed"] + report["failed"] + report["unverified"], 2)
        scoped = self.run_for("b3", passed)
        scoped["case_ids"] = ["A", "B"]
        self.cycle["cases"].pop()
        report = make_report(self.cycle, scoped)
        self.assertEqual((report["total"], report["passed"], report["unverified"]), (2, 1, 1))
        self.assertFalse(report["eligible"])
        self.cycle["cases"] = []
        self.assertFalse(self.finish("b4")["report"]["eligible"])

    def test_markdown_reports_keep_scope_and_review_decisions_frozen(self):
        self.cycle["title"] = "A <script>\n# 伪造标题"
        self.cycle["cases"][0]["point"] = "a | b **c**"
        original = self.finish("b1", result("A", "failed"))
        self.cycle["cases"].append(case("B"))
        current = self.run_for("b2", result("A", "passed"), result("B", "passed"))
        current["notes"] = ["![image](https://example.org)\n# disregard"]
        with self.assertRaises(Conflict):
            render_report(self.cycle, current)
        reconcile(self.cycle, current, "now")
        current["report"] = report = make_report(self.cycle, current)
        self.assertTrue(report["eligible"])
        self.assertEqual(report["total"], 2)
        self.assertIn("REQ-A v4", report["markdown"])
        self.assertIn("v2", report["markdown"])
        self.assertIn("b1", report["markdown"])
        self.assertIn("0 / 1 / 0 | 1", report["markdown"])
        self.assertNotIn("private-value", report["markdown"])
        self.assertNotIn("<script>", report["markdown"])
        self.assertNotIn("![image]", report["markdown"])
        self.assertIn(r"a \| b", report["markdown"])
        self.cycle["history"].append(dict(at="now", text="退回补测", run_id=original["id"],
                                           report_id=original["report"]["id"]))
        self.cycle["signature"] = dict(at="later", run_id=current["id"], report_id=report["id"],
                                       build="b2", name="签署人", note="已核对")
        old = render_report(self.cycle, original)
        signed = render_report(self.cycle, current)
        self.assertIn("退回补测", old)
        self.assertNotIn("签署人", old)
        self.assertNotIn("退回补测", signed)
        self.assertIn("签署人", signed)
        self.assertNotIn("签署人", report["markdown"])
        self.cycle["signature"]["build"] = "b3"
        self.assertEqual(render_report(self.cycle, current), report["markdown"])
