"""Local checks must pass before a semantic reviewer can consider model descriptions."""
import unittest

from apps.api.app.personal.delegate_evidence import normalized_match, resolve


def item(description, *excerpts):
    return {"description": description, "sourceEvidence": list(excerpts)}


class EvidenceTests(unittest.TestCase):
    def test_exact_legacy_and_structured_evidence_share_one_coordinate_system(self):
        source = "📋 验收\n查询订单 A1001，页面显示“已发货”。\n补充\n另一笔订单返回 HTTP 404。"
        first, second = resolve(["查询订单 A1001，页面显示“已发货”。",
                                 item("返回 HTTP 404", "返回 HTTP 404")], source)
        self.assertEqual([first["id"], second["id"]], ["AC-001", "AC-002"])
        for record in (first, second):
            self.assertEqual(record["verification"], "exact")
            span, = record["evidence"]
            self.assertEqual(span["text"], source[span["start"]:span["end"]])
            self.assertEqual(span["text"], record["description"])

    def test_typographic_repair_preserves_original_symbols_and_offsets(self):
        source = "规则\n输入“华 南”，\n 页面 显示“支持配送”。\n其他要求"
        description = '输入"华 南", 页面显示"支持配送".'
        record, = resolve([description], source)
        self.assertEqual(record["verification"], "normalized")
        span, = record["evidence"]
        self.assertEqual(span["text"], source[3:source.index("\n其他")])
        self.assertEqual(span["text"], source[span["start"]:span["end"]])
        self.assertTrue(normalized_match(description, span["text"]))
        self.assertFalse(normalized_match(description.replace("华 南", "华南"), span["text"]))
        self.assertFalse(normalized_match("HTTP 2 00", "HTTP 200"))
        with self.assertRaisesRegex(ValueError, "AC-001"):
            resolve([item(description, '输入"华南", 页面显示"支持配送".')], source)

    def test_explicit_evidence_is_sorted_and_disconnected_spans_are_never_fabricated(self):
        a, b = "查询上海的配送范围，", "页面显示“可配送”。"
        for gap in ("", "\n文档备注\n"):
            source = a + gap + b
            row, = resolve([item("上海配送范围查询后应显示“可配送”", b, a)], source)
            self.assertEqual(row["verification"], "pending")
            self.assertEqual([s["text"] for s in row["evidence"]], [a, b])
            self.assertEqual(row["evidence"][1]["start"], len(a + gap))
            self.assertNotIn("文档备注", str(row))

    def test_legacy_rewrite_may_identify_a_candidate_but_never_self_approve(self):
        source = "用户首次发送消息后，系统应自动生成会话标题。"
        for text in ("首次发送消息时自动生成会话标题", "验证用户首次对话后能够自动生成会话标题"):
            result, = resolve([text], source)
            self.assertEqual(result["verification"], "pending")
            self.assertEqual(result["description"], text)
            self.assertEqual(result["evidence"][0]["text"], source)
        with self.assertRaisesRegex(ValueError, "AC-001"):
            resolve(["用户首次对话后自动生成会话标题"], source * 2)
        with self.assertRaisesRegex(ValueError, "AC-001"):
            resolve(["触发短信通知"], source)

    def test_no_automatic_acceptance_for_clipped_or_reversed_prohibitions(self):
        for candidate, source in (
            ("可配送", "页面显示不可配送"),
            ("点击提交", "禁止用户点击提交"),
            ("取消订单", "请勿\n取消订单"),
            ("支付", "禁止执行支付"),
            ("send", "must not send"),
            (item("允许用户删除", "不允许用户删除"), "不允许用户删除"),
            (item("页面显示已发货", "页面不显示已发货"), "页面不显示已发货"),
            (item("提交后审批通过", "查询审批结果"), "查询审批结果"),
        ):
            with self.subTest(candidate=candidate), self.assertRaisesRegex(ValueError, "AC-001"):
                resolve([candidate], source)

    def test_numeric_ids_operations_input_and_state_may_not_drift(self):
        for excerpt, source in (
            ("HTTP 20", "HTTP 200"),
            ("10", "数量为 100"),
            ("10", "数量为 10.3"),
            ("10", "比例为 10%"),
            ("10", "数量为 -10"),
            ("A100", "订单 A1001"),
            ("1001", "订单 A1001"),
            (item("改为 HTTP 401", "返回 HTTP 400"), "返回 HTTP 400"),
            (item("POST /x 返回 HTTP 200", "GET /x 返回 HTTP 200"), "GET /x 返回 HTTP 200"),
            ("GET /users 返回 HTTP 200", "GET /orders 返回 HTTP 200"),
            (item("available = false", "available = true"), "available = true"),
            (item("输入北京", "输入“上海”"), "输入“上海”"),
            (item("输入“北京”", "输入“上海”"), "输入“上海”"),
            ("在城市输入框输入北京", "在城市输入框输入上海"),
            ("先输入“第二列”；再输入“第一列”", "先输入“第一列”；再输入“第二列”"),
            ("查询北京的配送范围，页面显示“可配送”。", "查询上海的配送范围，页面显示“可配送”。"),
        ):
            with self.subTest(excerpt=excerpt), self.assertRaisesRegex(ValueError, "AC-001"):
                resolve([excerpt], source)

    def test_ambiguous_repeated_and_missing_sources_never_echo_model_text(self):
        source = "测试数据甲，页面显示通过。测试数据乙，页面显示通过。"
        for value in (item("测试数据甲", "测试数据甲", "数据甲"), item("虚构敏感值", "虚构敏感值"),
                      item("测试数据甲"), "页面显示通过", "测试数据甲"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "AC-002") as caught:
                resolve(["测试数据甲", value], source)
            self.assertNotIn("虚构敏感值", str(caught.exception))
