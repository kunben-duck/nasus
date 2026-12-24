"""P13 independent question review through the ordinary offline model boundary."""
import json
import unittest
from unittest.mock import patch

from apps.api.app.personal import agent_generation, agent_model, delegate_decision_review, node_output, provider


TITLE = "超长标题按配置上限截断，默认最多 50 个码点。"
HIDDEN = "本轮不纳入银行账号隐藏能力。"
Q = "标题长度上限是多少？"


def item(question=Q, identity="Q-001", **changes):
    return dict(id=identity, question=question, reason="需要核对本轮规则。", kind="missing", criteria=[]) | changes


def row(verdict, identity="Q-001", **changes):
    return dict(id=identity, reason="已逐项核对。", verdict=verdict, **changes)


class DecisionReviewTests(unittest.TestCase):
    def setUp(self):
        self.config = provider.ModelConfig(name="offline", model="offline", url="https://model.invalid")
        self.events = []
        recorder = node_output.Recorder("decision", lambda **event: self.events.append(event))
        self.key = "offline-test-key"
        recorder.protect(self.key)
        self.enterContext(recorder.bind())
        self.send = self.enterContext(patch.object(agent_model, "post_chat"))
        self.conditions = [dict(id="AC-001", statement="标题长度", evidence=[TITLE], status="verified")]
        self.memory = [dict(id="M-007", question="标题上限是多少？", answer="不大于50。",
                            source="user", stage="analysis", status="resolved", criteria=["AC-001"], round=1)]
        self.brief = "\n".join((TITLE, HIDDEN, self.memory[0]["answer"]))

    def check(self, items, rows, **extras):
        response = dict(reviews=rows)
        text = json.dumps(response, ensure_ascii=False)
        self.send.return_value = dict(choices=[dict(message=dict(role="assistant", content=text), finish_reason="stop")])
        return delegate_decision_review.review(self.config, self.key, self.brief, items, self.memory, self.conditions,
                                               **extras)

    def test_independent_review_orders_answers_and_keeps_pending_choices_separate(self):
        items = [item(), item("哪个租户？", "Q-002"), item("银行账号隐藏能力纳入本轮吗？", "Q-003")]
        rows = [row("excluded", "Q-003", answer=HIDDEN),
                row("missing", "Q-002", options=["甲", "乙", "乙"], multiple=True, recommendation="甲"),
                row("requirement", answer=TITLE, criteria=["AC-001"], confidence=.9)]
        result = self.check(items, rows, feedback="重新核对问题编号")
        self.assertEqual([r["id"] for r in result], [i["id"] for i in items])
        self.assertEqual([r["verdict"] for r in result], ["requirement", "missing", "excluded"])
        self.assertEqual([r["answer"] for r in result], [TITLE, "", HIDDEN])
        self.assertEqual(result[0]["criteria"], ["AC-001"])
        self.assertEqual(result[1]["options"], ["甲", "乙"])
        self.assertTrue(result[1]["multiple"])
        self.assertEqual(result[1]["recommendation"], "甲")
        self.send.assert_called_once()
        request = self.send.call_args.args[2]
        self.assertNotIn("tools", request)
        user = json.loads(request["messages"][1]["content"])
        self.assertEqual(user, dict(requirement=self.brief, clarification_items=items, decision_memory=self.memory,
                                    acceptance=self.conditions, feedback="重新核对问题编号"))
        self.assertNotIn(TITLE, str(self.events))

    def test_semantic_match_reuses_original_answer_not_the_generated_text(self):
        answer, = self.check([item()], [row("history", memory_id="M-007", answer="1000")])
        self.assertEqual(answer["verdict"], "history")
        self.assertEqual(answer["answer"], "不大于50。")
        self.memory[0].update(status="excluded", question="银行账号脱敏需要覆盖吗？", answer="明确排除。")
        answer, = self.check([item("银行账号脱敏需要验收吗？")], [row("history", memory_id="M-007")])
        self.assertEqual((answer["verdict"], answer["answer"]), ("excluded", "明确排除。"))

    def test_unbound_superseded_and_unrelated_memory_never_settle_a_question(self):
        shape = self.memory[0]
        for change in (dict(status="pending"), dict(status="superseded"), dict(id="M-008"),
                       dict(question="地区是什么？"), dict(criteria=["AC-002"]), dict(source="automatic")):
            self.memory = [shape | change]
            result, = self.check([item(criteria=["AC-001"])], [row("history", memory_id="M-007")])
            self.assertEqual((result["verdict"], result["answer"]), ("missing", ""))
        for q1, q2 in [("字段 SKU 取值？", "字段 sku 取值？"), ("场景03标题长度？", "场景08标题长度？")]:
            self.memory = [shape | dict(question=q1)]
            self.assertEqual(self.check([item(q2)], [row("history", memory_id="M-007")])[0]["verdict"], "missing")

    def test_only_original_unambiguous_evidence_can_resolve(self):
        self.brief += "\n示例：标题长度默认 30。\n标题规则不得排除。"
        for candidate in (row("requirement", answer=TITLE.replace("50", "51")),
                          row("requirement", answer="标题长度默认 30。"), row("requirement", answer=HIDDEN),
                          row("excluded", answer="标题规则不得排除。"), row("excluded", answer=TITLE),
                          row("excluded", memory_id="M-007"), row("history")):
            with self.subTest(candidate=candidate):
                result, = self.check([item()], [candidate])
                self.assertEqual((result["verdict"], result["answer"]), ("missing", ""))

    def test_foreign_answer_cannot_displace_exact_match_or_unresolved_disagreement(self):
        self.memory.append(self.memory[0] | dict(id="M-008", question=Q, answer="最多 48 个码点。"))
        result, = self.check([item()], [row("history", memory_id="M-007")])
        self.assertEqual(result["verdict"], "missing")
        self.memory[0].update(question=Q)
        result, = self.check([item()], [row("history", memory_id="M-008")])
        self.assertEqual((result["verdict"], result["answer"]), ("conflict", ""))

    def test_related_scenarios_and_scope_notes_have_separate_effects(self):
        new = "自动新建时显示文件名。"
        excluded = "范围外：银行账号隐藏能力。"
        self.brief += "\n" + new + "\n" + excluded
        results = self.check([item("已有会话显示什么？"), item("是否核对银行账号隐藏能力？", "Q-002")],
                             [row("requirement", answer=new), row("excluded", "Q-002", answer=excluded)])
        self.assertEqual([r["verdict"] for r in results], ["missing", "excluded"])

    def test_conflict_cannot_be_downgraded_and_no_options_are_preapproved(self):
        for proposal in (row("missing"), row("requirement", answer=TITLE), row("history", memory_id="M-007")):
            result, = self.check([item(kind="conflict")], [proposal])
            self.assertEqual((result["verdict"], result["answer"]), ("conflict", ""))
        self.conditions[0]["status"] = "conflict"
        result, = self.check([item(criteria=["AC-001"])], [row("requirement", answer=TITLE)])
        self.assertEqual(result["verdict"], "conflict")
        result, = self.check([item()], [row("missing", options=["甲"], multiple=True,
                                           recommendation="乙", answer="甲")])
        self.assertEqual((result["answer"], result["recommendation"], result["multiple"]), ("", "", False))

    def test_automatic_verdict_is_for_test_design_not_business_rules(self):
        for category, question in (("technical", "测试报告的模板是什么？"),
                                   ("test_data", "超长标题的具体输入字符与数量是什么？"),
                                   ("optional", "是否额外覆盖移动端场景？")):
            result, = self.check([item(question)], [row("automatic", category=category, answer="要求 56 个字符")])
            self.assertEqual(result["verdict"], "automatic")
            self.assertNotIn("56", result["answer"])
        for category, question in (("technical", "测试报告模板和服务成功条件是什么？"),
                                   ("test_data", "超长标题测试数据具体上限是多少？"),
                                   ("optional", "可选场景的预期是什么？"), ("other", Q)):
            result, = self.check([item(question)], [row("automatic", category=category)])
            self.assertEqual(result["verdict"], "missing")
        self.conditions[0]["status"] = "missing"
        result, = self.check([item("超长标题的具体输入字符是什么？")], [row("automatic", category="test_data")])
        self.assertEqual(result["verdict"], "missing")

    def test_reject_missing_duplicate_or_foreign_identifiers(self):
        for group in ([], [item(), item()], [item(identity=str(i)) for i in range(6)]):
            with self.assertRaises(provider.ModelError):
                self.check(group, [])
        self.send.assert_not_called()
        for group in ([], [row("missing", "Q-999")], [row("missing"), row("missing")],
                      [row("missing", criteria=["AC-999"])]):
            with self.assertRaises(agent_generation.InvalidResult):
                self.check([item()], group)

    def test_unauthorized_fields_and_unknown_transport_result_are_never_converted_to_answers(self):
        with self.assertRaises(provider.ModelError) as error:
            self.check([item()], [row("requirement", answer=TITLE, sign=True)])
        self.assertNotIsInstance(error.exception, agent_generation.InvalidResult)
        self.send.side_effect = provider.ModelError("结果未知", unknown=True)
        with self.assertRaises(provider.ModelError) as error:
            self.check([item()], [row("missing")])
        self.assertTrue(error.exception.unknown)
        self.assertEqual(self.send.call_count, 2)
