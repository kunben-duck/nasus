"""P6 traceability from literal acceptance conditions to this run's assertions."""
from copy import deepcopy
import unittest

from apps.api.app.personal import cycle_intent, cycle_quality, cycle_ui, delegate_coverage, delegate_http


FIRST = "GET /delivery 返回 HTTP 200，available = true。"
SECOND = "GET /region 返回 HTTP 200，enabled = true。"
UI = "在城市输入框输入“上海”，点击“查询”按钮，页面显示“可配送”。"
QUERY = "在城市输入框输入“上海”，点击“查询”按钮"


def row(source, *steps):
    return dict(source=source, point="配送", content=dict(title="配送查询", precondition="",
                steps=[dict(action=a, expected=e) for a, e in steps]))


class ChecklistTests(unittest.TestCase):
    def test_independent_grounded_checklist_is_idempotent_and_preserves_model_entries(self):
        brief = FIRST + "\n" + SECOND + "\n本次只检查原需求中的两项。\n返回字段为 available。"
        criteria = [FIRST]
        actual = delegate_coverage.checklist(brief, criteria)
        self.assertEqual(actual, [FIRST, SECOND])
        self.assertEqual(criteria, [FIRST])
        self.assertEqual(delegate_coverage.checklist(brief, actual), actual)
        self.assertEqual(delegate_http.explicit_read(actual[1], brief, "地区")["steps"][0]["action"], "GET /region")
        self.assertEqual(delegate_coverage.checklist(brief, [FIRST[:-1]]), [FIRST[:-1], SECOND])

    def test_keep_quotes_query_strings_and_decimals_intact_and_exclude_scope_notes(self):
        note = "背景：旧版显示“缺货”。\n请勿调用 GET /reset。\n不涉及历史记录展示。\n"
        message = "点击“通知”按钮，页面显示“成功。请继续；再试？”！"
        query = "GET /items?q=a 返回 HTTP 200，data.price = 3.5。"
        brief = note + "1. " + UI + message + "\n- " + query + "\n2、必须显示拒绝原因"
        self.assertEqual(delegate_coverage.checklist(brief, []), [UI, message, query, "必须显示拒绝原因"])

    def test_semicolon_delimited_explicit_reads_can_be_used_directly(self):
        brief = FIRST[:-1] + "；" + SECOND
        rules = delegate_coverage.checklist(brief, [])
        self.assertEqual(rules, [FIRST[:-1], SECOND])
        for rule in rules:
            self.assertTrue(delegate_http.explicit_read(rule, brief, "查询"))

    def test_headings_and_context_do_not_authorize_extra_checks(self):
        brief = ("## 需求背景\n原先显示“缺货”。\n禁止以下操作：\n" + FIRST +
                 "\n接口地址 GET /items\n## 验收条件\n1. " + UI + "\n验收条件 2：" + SECOND)
        self.assertEqual(delegate_coverage.checklist(brief, [UI]), [UI, SECOND])

    def test_one_broad_quote_cannot_cover_unexecuted_endpoints_or_partial_assertions(self):
        other = FIRST.replace("delivery", "deliveries")
        text = FIRST + other
        first = row(text, ("GET /delivery", "HTTP 200，available = true"))
        self.assertEqual(delegate_coverage.links([FIRST, other, text], [first]),
                         [[dict(row=0, step=1)], [], []])
        second = row(other, ("GET /deliveries", "HTTP 200，available = true"))
        self.assertEqual(delegate_coverage.links([text], [first, second]),
                         [[dict(row=0, step=1), dict(row=1, step=1)]])
        for expected in ("HTTP 200", "HTTP 200，available = 1", "HTTP 200，available = false"):
            with self.subTest(expected=expected):
                partial = row(FIRST, ("GET /delivery", expected))
                self.assertEqual(delegate_coverage.links([FIRST], [partial]), [[]])

    def test_same_message_different_action_negation_and_reuse(self):
        other = UI.replace("上海", "杭州")
        item = row(UI + other, (QUERY, "页面显示“可配送”"))
        item["case_id"] = "history"
        self.assertEqual(delegate_coverage.links([UI, other], [item]), [[dict(row=0, step=1)], []])
        ambiguous = row(UI + other, ("点击查询", "页面显示“可配送”"))
        self.assertEqual(delegate_coverage.links([UI, other], [ambiguous]), [[], []])
        opposite = "点击“查询”，页面不显示“可配送”。"
        for expected in ("显示“可配送”", "“可配送”"):
            self.assertEqual(delegate_coverage.links([opposite], [row(opposite, ("点击“查询”", expected))]), [[]])
        self.assertEqual(delegate_coverage.links([UI], [row(UI, (QUERY, "“上海”"))]), [[]])

    def test_every_joint_outcome_requires_an_assertion(self):
        rule = UI[:-1] + "且提交按钮禁用。"
        item = row(rule, (QUERY, "页面显示“可配送”"))
        self.assertEqual(delegate_coverage.links([rule], [item]), [[]])
        item["content"]["steps"][0]["expected"] += "且提交按钮禁用"
        self.assertEqual(delegate_coverage.links([rule], [item]), [[dict(row=0, step=1)]])


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.rule = UI[:-1] + "且提交按钮禁用。"
        content = row(self.rule, (QUERY, "页面显示“可配送”且提交按钮禁用"))["content"]
        steps = cycle_intent.plan(content, "/qa")
        self.case = dict(case_id="a", number="TC-A", revision=1, design_id="design", design_revision=1,
                         content=content, steps=steps, point="配送", basis=self.rule, auto_ui=True, reused=False)
        evidence = [dict(index=i, method="UI", action=s["action"], path=cycle_ui.logical_path(s),
                         source_step=s["source_step"], status="passed", duration_ms=2, actual="通过", expected="检查")
                    for i, s in enumerate(steps, 1)]
        self.result = dict(case_id="a", steps=evidence, status="passed", summary="通过")
        self.run = dict(id="r1", kind="initial", build="b1", priority=[], notes=[], results=[self.result],
                        started_at="today", finished_at="today", error="", case_ids=["a"])
        self.d = dict(stage="execution", design_id="req", design_revision=1, review="已复核", questions=[],
                      generated=1, reused=0, answers=[], summary="可测", code_summary="", risks=[],
                      criteria=[self.rule], requirement=self.rule, p6=True,
                      coverage=[dict(criterion=self.rule, checks=[dict(case_id="a", step=1)])])
        self.cycle = dict(id="cycle", title="配送", build="b1", environment="qa", cases=[self.case],
                          browser_authorized=True, entry_path="/qa", issues=[], runs=[self.run], delegation=self.d)

    def report(self):
        return cycle_quality.make_report(self.cycle, self.run)

    def test_source_step_is_resolved_to_assertions_only_and_reports_are_frozen(self):
        first = self.report()
        self.assertTrue(first["eligible"], first["blockers"])
        self.assertEqual(first["coverage"][0]["checks"],
                         [dict(case_id="a", step=1, assertions=[4, 5], status="passed")])
        self.assertIn("TC-A | 1 | 4、5 | 通过", first["markdown"])
        self.result["steps"][-1]["status"] = self.result["status"] = "failed"
        failed = self.report()
        self.assertFalse(failed["eligible"])
        self.assertEqual(failed["coverage"][0]["status"], "failed")
        self.assertEqual(first["coverage"][0]["status"], "passed")
        self.result["steps"].pop()
        self.result["status"] = "passed"
        self.assertEqual(self.report()["coverage"][0]["status"], "unverified")

    def test_missing_empty_shifted_or_unknown_bindings_prevent_signing(self):
        original = deepcopy(self.d["coverage"])
        del self.d["coverage"]
        self.assertFalse(self.report()["eligible"])
        for checks in ([], [dict(case_id="other", step=1)], [dict(case_id="a", step=2)],
                       [dict(case_id="a", step=True)], original[0]["checks"] * 2):
            self.d["coverage"] = [dict(criterion=self.rule, checks=checks)]
            self.assertFalse(self.report()["eligible"])
        self.d["coverage"] = original
        self.d["requirement"] += SECOND
        self.assertFalse(self.report()["eligible"])

    def test_changed_plan_or_mismatched_observation_does_not_certify(self):
        self.case["steps"][-1]["action"] = self.result["steps"][-1]["action"] = "expect_enabled"
        self.assertFalse(self.report()["eligible"])
        self.case["steps"][-1]["action"] = self.result["steps"][-1]["action"] = "expect_disabled"
        self.result["steps"][-1]["source_step"] = 0
        self.assertFalse(self.report()["eligible"])

    def test_model_assisted_hash_navigation_compares_the_expanded_plan(self):
        entry = "/app?mode=test#/main"
        content = row("", ("轻触“查询”", "页面跳转到 #/results"))["content"]
        plan = cycle_intent.validate(content, entry, [dict(action="click", selector="查询", source_step=1),
                                                     dict(action="expect_url", path="#/results", source_step=1)])
        self.case.update(plan_source="model", content=content, steps=plan)
        self.cycle.update(entry_path=entry)
        self.assertEqual(cycle_quality._assertions(self.cycle, self.case), {1: [3]})
        self.assertEqual(plan[-1]["path"], "/app#/results")
        plan[-1]["path"] = "/other#/results"
        self.assertFalse(cycle_quality._assertions(self.cycle, self.case))

    def test_distinct_http_steps_are_observed_individually(self):
        text = FIRST + SECOND
        content = row(text, ("GET /delivery", "HTTP 200，available = true"),
                      ("GET /region", "HTTP 200，enabled = true"))["content"]
        plan = delegate_http.plan(content, text)
        self.case.update(auto_ui=False, basis=text, content=content, steps=plan)
        self.cycle["allow_writes"] = False
        self.d.update(requirement=text, criteria=[FIRST, SECOND], coverage=[
            dict(criterion=rule, checks=[dict(case_id="a", step=i)]) for i, rule in enumerate([FIRST, SECOND], 1)])
        self.result["steps"] = [dict(index=i, method="GET", path=p["path"], expected="HTTP 200",
                                     actual="HTTP 200", status="passed", duration_ms=1)
                                for i, p in enumerate(plan, 1)]
        self.assertTrue(self.report()["eligible"])
        self.result["steps"].pop()
        self.result["status"] = self.result["steps"][0]["status"] = "failed"
        coverage = self.report()["coverage"]
        self.assertEqual([c["status"] for c in coverage], ["failed", "unverified"])
        self.assertEqual(coverage[1]["checks"][0]["assertions"], [])

    def test_legacy_cycles_have_no_new_gate_or_fields(self):
        del self.d["coverage"], self.d["p6"]
        report = self.report()
        self.assertTrue(report["eligible"])
        self.assertNotIn("coverage", report)
        self.assertNotIn("验收条件与断言证据", report["markdown"])
