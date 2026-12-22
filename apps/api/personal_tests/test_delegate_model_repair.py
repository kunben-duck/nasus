"""Only correctable results can reach the delegated cycle's repair policy."""
import json
import unittest
from unittest.mock import patch

from apps.api.app.personal import agent_generation, agent_model, delegate_model as model, node_output, provider
from apps.api.personal_tests.test_delegate_model import CASE, PLAN, POINT, QUALITY, ROW, RULE


BATCH = {"items": [{"number": 1, "cases": [CASE]}]}
REVIEW = {"summary": "已核对", "issues": []}


class ModelRepairTests(unittest.TestCase):
    def setUp(self):
        self.config = provider.ModelConfig(name="本机测试", model="offline", url="https://model.invalid")
        self.key = "temporary-model-key"
        self.args = self.config, self.key
        recorder = node_output.Recorder("repair", lambda **event: None)
        recorder.protect(self.key)
        self.enterContext(recorder.bind())
        self.send = self.enterContext(patch.object(agent_model, "post_chat"))

    def reply(self, value, **changes):
        content = value if isinstance(value, str) else json.dumps(value)
        message = {"role": "assistant", "content": content, **changes}
        self.send.return_value = {"choices": [{"message": message, "finish_reason": "stop"}]}

    def test_feedback_is_separate_data_and_keeps_local_batch_numbers(self):
        feedback = '第 7 行缺少查询动作，"expected" 有误'
        for call, args, reply in [
            (model.quality, (RULE,), QUALITY),
            (model.plan, (RULE, [], {}), PLAN),
            (model.generate, ([dict(POINT, number=7)], {"requirement": RULE}), BATCH),
            (model.review, (RULE, [ROW]), REVIEW),
        ]:
            with self.subTest(stage=call.__name__):
                self.reply(reply)
                call(*self.args, *args, None, feedback=feedback)
                system, user = self.send.call_args.args[2]["messages"]
                self.assertNotIn(feedback, system["content"])
                self.assertIn("feedback", system["content"])
                data = json.loads(user["content"])
                self.assertEqual(data.pop("feedback"), feedback)
                self.assertNotIn(feedback, str(data))
                if call is model.generate:
                    self.assertEqual(data["points"], [dict(POINT, number=1)])
                    self.assertIn("从 1 开始", system["content"])
        self.assertEqual(self.send.call_count, 4)

    def test_correction_cannot_supply_missing_evidence(self):
        invented = "操作后显示已禁用"
        bad_case = dict(CASE, steps=[dict(CASE["steps"][0], expected=invented)])
        for call, args, reply in [
            (model.quality, (RULE,), dict(QUALITY, criteria=[invented])),
            (model.plan, (RULE, [], {}), dict(PLAN, points=[dict(POINT, source=invented)])),
            (model.generate, ([POINT], {}), {"items": [{"number": 1, "cases": [bad_case]}]}),
        ]:
            self.reply(reply)
            with self.subTest(stage=call.__name__), self.assertRaises(agent_generation.InvalidResult) as caught:
                call(*self.args, *args, feedback=invented)
            self.assertNotIn(invented, str(caught.exception))

    def test_incomplete_structures_and_wrong_numbers_are_correctable(self):
        for call, args, reply in [
            (model.quality, (RULE,), "invalid-json"),
            (model.quality, (RULE,), dict(QUALITY, criteria=[])),
            (model.plan, (RULE, [], {}), dict(PLAN, points=[])),
            (model.generate, ([POINT], {}), {"items": [{"number": 2, "cases": [CASE]}]}),
            (model.review, (RULE, [ROW]), {"summary": "缺少字段"}),
        ]:
            self.reply(reply)
            with self.subTest(stage=call.__name__), self.assertRaises(agent_generation.InvalidResult) as caught:
                call(*self.args, *args)
            self.assertFalse(caught.exception.unknown)
        self.assertEqual(self.send.call_count, 5)

    def test_review_keeps_business_questions_separate_from_indexed_repairs(self):
        review = dict(REVIEW, issues=["是否需要区分地区？"], repairs=[dict(row=2, reason="补齐回读步骤")])
        self.reply(review)
        self.assertEqual(model.review(*self.args, RULE, [ROW, ROW]), review)
        self.reply(REVIEW)
        self.assertEqual(model.review(*self.args, RULE, [ROW]), REVIEW)
        self.assertNotIn("feedback", json.loads(self.send.call_args.args[2]["messages"][1]["content"]))

    def test_review_refuses_ambiguous_indices_and_empty_reasons(self):
        repair = dict(row=1, reason="漏掉第一个动作")
        invalid = [[dict(repair, row=n)] for n in (0, 2, True, "1")]
        for repairs in [*invalid, [repair, repair], [dict(repair, reason=" ")]]:
            self.reply(dict(REVIEW, repairs=repairs))
            with self.subTest(repairs=repairs), self.assertRaises(agent_generation.InvalidResult):
                model.review(*self.args, RULE, [ROW])

    def test_forbidden_fields_hidden_text_and_tool_calls_never_request_repair(self):
        tool = dict(id="t", type="function", function=dict(name="other", arguments="{}"))
        for data, extras in [
            (dict(REVIEW, sign=True), {}),
            ({"summary": self.key}, {}),
            (dict(REVIEW, repairs=[dict(row=1, reason='{"password":"private"}')]), {}),
            (dict(REVIEW, repairs=[dict(row=8, reason="<think>hidden</think>")]), {}),
            ("<think>hidden</think>{", {}),
            (REVIEW, dict(tool_calls=[tool])),
        ]:
            self.reply(data, **extras)
            with self.subTest(data=data), self.assertRaises(provider.ModelError) as caught:
                model.review(*self.args, RULE, [ROW])
            self.assertNotIsInstance(caught.exception, agent_generation.InvalidResult)
            self.assertNotIn(self.key, str(caught.exception))
        self.reply(dict(PLAN, points=[dict(POINT, source=self.key)]))
        with self.assertRaises(provider.ModelError) as caught:
            model.plan(*self.args, RULE, [], {})
        self.assertNotIsInstance(caught.exception, agent_generation.InvalidResult)

    def test_delegation_stops_on_a_hidden_precondition_before_repair_or_execution(self):
        self.reply({"items": [{"number": 1, "cases": [dict(CASE, precondition=self.key)]}]})
        with self.assertRaises(provider.ModelError) as caught:
            model.generate(*self.args, [POINT], {})
        self.assertNotIsInstance(caught.exception, agent_generation.InvalidResult)
        self.send.assert_called_once()

    def test_invalid_inputs_and_transport_errors_are_not_correctable(self):
        for call, args in [(model.generate, ([POINT, POINT], {})), (model.review, (RULE, []))]:
            with self.subTest(stage=call.__name__), self.assertRaises(provider.ModelError) as caught:
                call(*self.args, *args)
            self.assertNotIsInstance(caught.exception, agent_generation.InvalidResult)
        self.send.assert_not_called()
        for unknown in (True, False):
            self.send.side_effect = provider.ModelError("连接中断", unknown=unknown)
            with self.assertRaises(provider.ModelError) as caught:
                model.quality(*self.args, RULE)
            self.assertIs(caught.exception, self.send.side_effect)
        self.assertEqual(self.send.call_count, 2)
