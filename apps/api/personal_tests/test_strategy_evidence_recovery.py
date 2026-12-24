"""Recovery must bind an assertion to the current AC and re-run ordinary admission."""
import unittest
from unittest.mock import patch

from apps.api.app.personal import cycle_execution, delegate_acceptance, delegate_strategy
from apps.api.personal_tests import test_delegate_p14
from apps.api.personal_tests.test_delegate_p15 import strategy
from apps.api.personal_tests.test_p19_dialogue import BRIEF, FIRST, SECOND

RULES = [
    '用户点击“查询”按钮，然后点击“刷新”按钮，回复区显示“成功”。',
    '用户点击“搜索”按钮后，点击“预览”按钮，页面显示“明细”。',
    '用户在“问题”输入框输入“法国”并点击“查询”按钮，页面显示“巴黎”。',
]
EXPECTED = ['回复区显示“成功”', '页面显示“明细”', '页面显示“巴黎”']


class EvidenceRecovery(unittest.TestCase):
    def setUp(self):
        self.plan = test_delegate_p14.StrategyFlow()
        self.addCleanup(self.plan.doCleanups)
        self.plan.setUp()
        self.f = self.plan.f
        self.review = []

        def hook(phase, user, result):
            self.plan.hook(phase, user, result)
            if phase == "planning":
                result.update(points=[dict(title="查询操作", source="AC-001")])
            if phase == "review":
                self.review.append(user)

        self.f.hook = hook

    def run_to_execution(self, text, **options):
        with self.f.ws.transaction(write=True) as db:
            db.execute("UPDATE designs SET requirement=? WHERE id='req'", (text,))
        self.f.start(allow_writes=True, prepare_sessions=True, **options)
        with patch.object(cycle_execution, "execute") as execute:
            self.assertTrue(self.f.service.run_next())
        self.assertEqual(execute.call_count, 1, self.f.read()["delegation"]["issue"])
        cycle = execute.call_args.args[1]
        self.assertTrue(delegate_acceptance.valid(cycle["delegation"]))
        self.assertEqual(len(self.review), 1)
        return cycle

    def test_three_repeat_failures_keep_their_own_exact_results_and_all_actions(self):
        self.plan.rules = RULES
        self.plan.design = lambda user: [strategy(i["id"], text="模型改写的文案") for i in user["strategy_items"]]
        cycle = self.run_to_execution("\n".join(RULES))
        self.assertEqual(len(self.plan.proposals), 4)
        for n, request in enumerate(self.plan.proposals[1:]):
            item, = request["strategy_items"]
            self.assertEqual(item["id"], f"AC-{n+1:03}")
            self.assertEqual(item["expected_quotes"], [EXPECTED[n]])
        d = cycle["delegation"]
        self.assertEqual(d["criteria"], RULES)
        self.assertEqual([s["status"] for s in d["scenarios"]], ["ready"] * 3)
        self.assertEqual([s["expected"] for s in d["strategies"]], EXPECTED)
        for record in d["strategies"]:
            self.assertEqual((record["attempts"], record["source"]), (2, "local"))
            self.assertEqual(record["history"][0]["code"], "expected_evidence")
        self.assertEqual([c["basis"] for c in cycle["cases"]], RULES)
        self.assertEqual([[s["selector"] for s in c["steps"][1:-1]] for c in cycle["cases"]],
                         [["查询", "刷新"], ["搜索", "预览"], ["问题", "查询"]])
        self.assertEqual(cycle["cases"][-1]["steps"][1]["value"], "法国")
        self.assertNotIn("模型改写的文案", str(self.review))
        self.assertNotIn("模型改写的文案", str(cycle["cases"]))

    def test_code_context_is_preserved_without_resplitting_dialogues(self):
        cycle = self.run_to_execution(BRIEF, include_code=True)
        self.assertEqual(self.f.calls, ["review"])
        self.assertEqual(cycle["delegation"]["criteria"], [FIRST, SECOND])
        self.assertEqual(self.review[0]["context"]["code"], cycle["delegation"]["code_summary"])
        self.assertTrue(self.review[0]["context"]["code"])
        self.assertEqual([len(c["steps"]) for c in cycle["cases"]], [6, 8])

    def test_source_reconstruction_cannot_borrow_or_discard_an_obligation(self):
        invalid = ["先调用上游服务，" + RULES[0], "若已开通账户，" + RULES[1],
                   "禁止" + RULES[1], "示例：" + RULES[0], "标题不超过20个字。",
                   "系统应正常响应并自动总结标题。", "重复3次" + RULES[2]]
        for rule in invalid:
            with self.subTest(rule=rule):
                self.assertFalse(delegate_strategy.recover_literal(
                    rule, rule + "\n" + FIRST, "AC-001", "expected_evidence", allow_writes=True))
        self.assertIsNone(delegate_strategy.recover_literal(
            FIRST, FIRST, "AC-001", "expected_evidence", allow_writes=False))
        self.assertIsNone(delegate_strategy.recover_literal(
            RULES[0], RULES[0], "AC-001", "target_mismatch", allow_writes=True))
