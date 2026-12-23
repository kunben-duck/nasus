"""P7 keeps evidence anchored to user text. Similarity alone cannot authorize an assertion."""
import unittest

from apps.api.app.personal.delegate_evidence import anchors_changed, candidates, locate


class EvidenceTests(unittest.TestCase):
    def assert_source(self, brief, ref, expected, source="需求原文"):
        self.assertIsNotNone(ref)
        self.assertEqual(brief[ref["start"]:ref["end"]], expected)
        self.assertEqual(ref["quote"], expected)
        self.assertEqual(ref["source"], source)

    def test_normalized_search_preserves_exact_literal_and_offset(self):
        raw = "点击“查询”按钮，\r\n  页面显示订单列表。"
        brief = "🛒 需求：\n" + raw
        self.assert_source(brief, locate(brief, raw), raw)
        self.assert_source(brief, locate(brief, '点击 "查询" 按钮, 页面显示订单列表'), raw[:-1])
        self.assert_source(brief, locate(brief, '点击 "查询" 按钮, 页面显示订单列表.'), raw)
        self.assert_source("数量限额为３０件", locate("数量限额为３０件", "数量限额为 30 件。"), "数量限额为３０件")
        self.assert_source("订单已完成", locate("订单已完成", "订单已完成。"), "订单已完成")

    def test_quotes_are_not_fuzzy_data(self):
        raw = "在编号框输入“Ａ B，2”，页面显示“可配送”。"
        self.assert_source(raw, locate(raw, '输入"Ａ B，2"'), "输入“Ａ B，2”")
        for quote in ("输入“ＡB，2”", "输入“A B，2”", "输入“Ａ B,2”", "页面展示“可配送”", "配送"):
            with self.subTest(quote=quote):
                self.assertIsNone(locate(raw, quote))

    def test_reject_partial_numbers_words_and_negation(self):
        for brief, quote in [
            ("未登录时不允许提交订单。", "允许提交订单"),
            ("禁止 提交", "提交"), ("must not show", "show"),
            ("严禁提交", "提交"), ("cannot submit", "submit"),
            ("金额为1200元", "200元"), ("金额为1200元", "金额为120"),
            ("成功率为99.9%", "成功率为99"), ("需扣减-15.00元", "15.00元"),
            ("订单数为12 3", "订单数为123"), ("金额1。 2", "金额1.2"), ("HTTP 2000", "HTTP 200"),
            ("GET /items?q=all 返回 HTTP 200", "GET /items"),
            ("GET /items", "GET /item"), ("Notable", "table"),
            ("没有依据", ""), ("原文。", "。"),
        ]:
            with self.subTest(brief=brief, quote=quote):
                self.assertIsNone(locate(brief, quote))
        brief = "访客不允许提交。会员允许提交。"
        ref = locate(brief, "允许提交")
        self.assertEqual(ref["start"], brief.rindex("允许提交"))

    def test_answers_are_separate_sources_and_cannot_expand_the_brief(self):
        requirement = "点击查询按钮"
        answers = ["页面显示订单列表。", "每页最多 20 条。"]
        brief = "\n".join([requirement, *answers])
        self.assert_source(brief, locate(brief, requirement, answers=answers), requirement)
        for n, reply in enumerate(answers, 1):
            ref = locate(brief, reply, answers=answers)
            self.assert_source(brief, ref, reply, f"第 {n} 次补充")
        self.assertIsNone(locate(brief, requirement + answers[0], answers=answers))
        self.assertIsNone(locate(requirement, answers[0], answers=answers))

    def test_context_excluded_even_for_duplicate_or_joined_excerpts(self):
        rule = "页面显示库存。"
        brief = "背景：页面显示库存。\n## 示例\n页面显示价格。\n## 验收条件\n" + rule
        self.assertIsNone(locate(brief, "页面显示价格"))
        self.assertEqual(locate(brief, rule)["start"], brief.rindex(rule))
        self.assertIsNone(locate("点击查询按钮\n背景：说明\n页面显示库存。", "点击查询按钮页面显示库存。"))
        proposals = candidates(brief, "库存价格页面展示")
        self.assertEqual(proposals, [locate(brief, rule)])

    def test_related_sentences_remain_candidates_only(self):
        action = "点击查询按钮。"
        result = "页面显示订单列表。"
        brief = f"- {action}\n保存草稿。\n{result}"
        summary = "点击查询按钮后展示订单列表"
        self.assertIsNone(locate(brief, summary, answers=[result]))
        related = candidates(brief, summary, answers=[result])
        self.assertEqual({r["quote"] for r in related}, {action, result})
        self.assertEqual({r["source"] for r in related}, {"需求原文", "第 1 次补充"})
        for ref in related:
            self.assertEqual(brief[ref["start"]:ref["end"]], ref["quote"])
        self.assertEqual(candidates(brief, "手机号必填"), [])
        self.assertEqual(len(candidates("\n".join(f"第{i}条通知。" for i in range(10)), "通知")), 4)

    def test_concrete_facts_checked_separately_from_semantic_review(self):
        quotes = ["在输入框输入“上海”后点击“查询”。", "GET /items?q=a 返回 HTTP 200，available = true。",
                  "每页显示２０条，成功率为 99.5%。"]
        self.assertFalse(anchors_changed('输入"上海"后最多返回20条', quotes))
        self.assertFalse(anchors_changed("查询城市后返回订单", quotes))
        self.assertFalse(anchors_changed("不可重复提交", ["禁止再次提交"]))
        for statement in ("输入“上海市”", "输入“杭州”", "GET /items?q=b", "POST /items?q=a",
                          "HTTP 201", "返回2条", "成功率为99.5", "available = false"):
            with self.subTest(statement=statement):
                self.assertTrue(anchors_changed(statement, quotes))
