"""A reviewed action and a separately quoted outcome form one executable obligation."""
from copy import deepcopy
import unittest
from unittest.mock import Mock

from apps.api.app.personal import cycle_intent, delegate_acceptance, delegate_checks
from apps.api.app.personal import delegate_coverage as coverage, delegate_repair as repair


CLICK = "点击“查询”按钮。"
FILL = "在“城市”输入框输入“上海”。"
RESULT = "页面显示订单列表。"
OTHER = "点击“重置”按钮，页面显示“已清空”。"


def assessed(requirement, quotes, answers=()):
    brief = "\n".join([requirement, *answers])
    proposals = [dict(statement="完成查询后查看结果", evidence=quotes)]
    records, _ = delegate_acceptance.prepare(brief, proposals, answers, retry=True)
    delegate_acceptance.decide(brief, answers, records[0],
                               dict(verdict="supported", evidence=quotes, reason="操作与结果相符。"))
    rules, cards = delegate_acceptance.finalize(brief, answers, records, [])
    return dict(requirement=requirement, answers=list(answers), p6=True, p7=True, criteria=rules,
                questions=[], acceptance=cards, repairs=[])


class MultiQuoteTests(unittest.TestCase):
    def test_answer_is_bound_to_action_once_and_can_be_drafted_locally(self):
        d = assessed(CLICK, [CLICK, RESULT], [RESULT])
        rule = CLICK + "\n" + RESULT
        self.assertEqual(d["criteria"], [rule])
        self.assertTrue(delegate_acceptance.valid(d))
        self.assertEqual(coverage.checklist(rule, d["criteria"], answers=[RESULT]), [rule])
        plan = repair.explicit_ui_plan(d)
        self.assertIsNotNone(plan)
        work = dict(context=dict(history=[]))
        repair.plan(d, work, rule, plan, Mock(), literal=True)
        self.assertFalse(work["points"])
        row, = work["rows"]
        self.assertEqual(row["source"], rule)
        self.assertEqual(row["content"]["steps"], [dict(action=CLICK[:-1], expected=RESULT[:-1])])
        self.assertEqual(repair.local_issues(d, work["rows"]), [])
        steps = cycle_intent.plan(row["content"], "/")
        self.assertEqual([s["action"] for s in steps], ["open", "click", "expect_text"])
        delegate_checks._validate_targets(steps, rule, False, requirement=rule)
        self.assertEqual(coverage.links([rule], [row]), [[dict(row=0, step=1)]])

    def test_disjoint_fragments_are_grouped_without_copying_intervening_text(self):
        brief = CLICK + "\n背景：旧版展示表格。\n" + RESULT
        d = assessed(brief, [CLICK, RESULT])
        rule = CLICK + "\n" + RESULT
        self.assertEqual(d["criteria"], [rule])
        self.assertIsNone(repair.explicit_ui_plan(d))
        work = dict(context=dict(history=[]))
        plan = dict(points=[dict(title=q, source=q) for q in (CLICK, RESULT)],
                    reuse=[], revisions=[], questions=[])
        repair.plan(d, work, brief, plan, Mock())
        self.assertFalse(work["points"])
        row, = work["rows"]
        self.assertEqual(row["source"], rule)
        self.assertNotIn("旧版", str(row))
        self.assertEqual(repair.local_issues(d, work["rows"]), [])
        delegate_checks.check_source({"delegation": d}, row)
        delegate_checks._validate_targets(cycle_intent.plan(row["content"], "/"), rule, False, requirement=brief)

    def test_adjacent_quotes_preserve_separator_and_additional_obligations(self):
        adjacent = CLICK[:-1] + "，" + RESULT
        brief = adjacent + "\n" + OTHER + "\n刷新后保持原值。"
        d = assessed(brief, [CLICK[:-1], RESULT])
        self.assertEqual(d["criteria"], [adjacent, OTHER, "刷新后保持原值。"])
        self.assertEqual(coverage.checklist(brief, d["criteria"]), d["criteria"])
        repeated = CLICK + "\n" + RESULT
        different = "点击“历史”按钮，" + RESULT
        self.assertEqual(coverage.checklist(repeated + different, [repeated]), [repeated, different])

    def test_steps_must_cover_all_actions_and_results_without_changing_order(self):
        rule = "\n".join([FILL, CLICK, RESULT, "提交按钮禁用。"])
        step = coverage.ui_step(rule)
        self.assertEqual(step["action"], FILL[:-1] + "，" + CLICK[:-1])
        self.assertEqual(step["expected"], RESULT + "\n提交按钮禁用")
        row = dict(source=rule, content=dict(steps=[step]))
        self.assertEqual(coverage.links([rule], [row]), [[dict(row=0, step=1)]])
        for change in (dict(action=CLICK[:-1]), dict(action=CLICK[:-1] + "，" + FILL[:-1]),
                       dict(action=step["action"].replace("上海", "南京")),
                       dict(expected=RESULT[:-1]), dict(expected="提交按钮禁用")):
            with self.subTest(change=change):
                invalid = deepcopy(row)
                invalid["content"]["steps"][0].update(change)
                self.assertEqual(coverage.links([rule], [invalid]), [[]])
        self.assertEqual(coverage.links([rule], [dict(row, source=step["expected"])]), [[]])

    def test_no_merging_distinct_scenarios_or_implicit_permissions(self):
        rule = CLICK + "\n" + RESULT
        for text in ("禁止" + rule, "背景：" + rule, CLICK + "\n示例：" + RESULT,
                     rule + "\n" + OTHER, rule + "\n点击“重置”按钮。",
                     CLICK + "\nGET /items 返回 HTTP 200。"):
            with self.subTest(text=text):
                self.assertIsNone(coverage.ui_step(text, min_actions=1))
        steps = cycle_intent.plan(dict(steps=[coverage.ui_step(rule, min_actions=1)]), "/")
        with self.assertRaises(delegate_checks.NeedsInput):
            delegate_checks._validate_targets(steps, rule, False, requirement="不得" + rule)
