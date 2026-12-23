"""Offline checks for delegated model aliases, redundant fields and safe diagnostics."""
import json
import unittest
from unittest.mock import patch

from apps.api.app.personal import agent_generation, agent_model, delegate_model, node_output, provider
from apps.api.personal_tests.test_delegate_model import CASE, PLAN, POINT, QUALITY, ROW, RULE


class ModelFieldsTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        recorder = node_output.Recorder("current-node", lambda **event: self.events.append(event))
        self.args = provider.ModelConfig(name="offline", model="offline", url="https://model.invalid"), "fake-model-key"
        recorder.protect(self.args[1])
        self.enterContext(recorder.bind())
        self.send = self.enterContext(patch.object(agent_model, "post_chat"))

    def reply(self, value):
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        message = dict(role="assistant", content=text)
        self.send.return_value = dict(choices=[dict(message=message, finish_reason="stop")])

    def test_unknown_notes_do_not_leave_the_node_or_cause_additional_model_calls(self):
        self.reply(dict(QUALITY, score=88, suggestions=["private-value"], private_label={"ignored": True}))
        self.assertEqual(delegate_model.quality(*self.args, RULE, propose=True), QUALITY)
        self.send.assert_called_once()
        event, = self.events
        self.assertEqual((event["kind"], event["activity_id"]), ("progress", "current-node"))
        self.assertIn("已过滤 3 个冗余字段", event["text"])
        self.assertIn("score", event["text"])
        self.assertNotIn("private", str(event))
        self.assertNotIn(RULE, str(event))

    def test_mixed_criteria_and_independent_review_keep_only_schema_fields(self):
        self.reply(dict(QUALITY, criteria=[RULE, {"criterion": "查询", "source": RULE, "score": 99},
                                           {"statement": "查询", "evidence": RULE}]))
        data = delegate_model.quality(*self.args, RULE, propose=True)
        criterion = dict(statement="查询", evidence=[RULE])
        self.assertEqual(data["criteria"], [RULE, criterion, criterion])
        self.assertIn("2 条单段原文", self.events[-1]["text"])
        item = dict(id="AC-001", statement="查询", evidence=[RULE])
        self.reply(dict(decisions=[dict(ac_id=item["id"], decision="supported", reason="一致",
                                        confidence=0.99, sources=[RULE])], resolvedQuestions=[1]))
        verdict = delegate_model.semantic(*self.args, RULE, [item], ["查询条件是否明确？"])
        self.assertEqual(verdict, dict(reviews=[dict(id=item["id"], verdict="supported", reason="一致",
                                                     evidence=[RULE])], resolved_questions=[1]))

    def test_plan_batch_review_and_schedule_use_their_own_contracts(self):
        self.reply(dict(PLAN, points=[dict(POINT, category="页面", priority="高")]))
        self.assertEqual(delegate_model.plan(*self.args, RULE, [], {}), PLAN)
        step = CASE["steps"][0]
        case = dict(CASE, case_id="fake", severity="medium", steps=[
            dict(operation=step["action"], expected_result=step["expected"], description="private")])
        self.reply(dict(items=[dict(number=1, test_cases=[case], suggestions=[], notes="private")]))
        self.assertEqual(delegate_model.generate(*self.args, [POINT], {}), [[CASE]])
        self.assertIn("expected_result → expected", self.events[-1]["text"])
        self.reply(dict(summary="通过", issues=[], passed=True, confidence=0.9))
        self.assertEqual(delegate_model.review(*self.args, RULE, [ROW]), dict(summary="通过", issues=[]))
        self.reply(dict(order=[2, 1], parallelism=2, strategy="private"))
        self.assertEqual(delegate_model.schedule(*self.args, [1, 2]), dict(order=[2, 1], parallelism=2))
        self.assertNotIn("private", str(self.events))

    def test_alias_collision_reports_trusted_path_without_overwriting_either_value(self):
        step = CASE["steps"][0]
        same = dict(step, expected_result=step["expected"])
        for alias in [same, dict(step, expected_result="private"), dict(expected_result="private", **step)]:
            self.reply(dict(items=[dict(number=1, cases=[dict(CASE, steps=[alias])])]))
            if alias == same:
                self.assertEqual(delegate_model.generate(*self.args, [POINT], {}), [[CASE]])
                continue
            with self.assertRaises(agent_generation.InvalidResult) as raised:
                delegate_model.generate(*self.args, [POINT], {})
            self.assertIn("$.items[0].cases[0].steps[0].expected", str(raised.exception))
            self.assertNotIn("private", str(raised.exception))
        self.assertNotIn("private", str(self.events))

    def test_duplicate_keys_and_wrong_types_cannot_be_silently_repaired(self):
        for reply in ['{"summary":"private","issues":["private"],"issues":[]}',
                      dict(summary="private", issues=[], repairs=[dict(row=True, reason="请修改")]),
                      dict(summary="private", issues=[], questions=["存在冲突"])]:
            self.reply(reply)
            with self.assertRaises(agent_generation.InvalidResult) as raised:
                delegate_model.review(*self.args, RULE, [ROW])
            self.assertNotIn("private", str(raised.exception))
        self.assertEqual(self.events, [])

    def test_correction_feedback_locates_missing_and_invalid_fields_in_the_mixed_schema(self):
        self.reply(dict(QUALITY, criteria=[RULE, dict(evidence=["private"]), dict(statement="测试", evidence=[3])]))
        with self.assertRaises(agent_generation.InvalidResult) as raised:
            delegate_model.quality(*self.args, RULE, propose=True)
        text = str(raised.exception)
        self.assertIn("缺少 $.criteria[1].statement", text)
        self.assertIn("检查 $.criteria[2].evidence[0]", text)
        self.assertNotIn("_Criterion", text)
        self.assertNotIn("private", text)

    def test_forbidden_or_hidden_fields_take_precedence_over_projection_and_repair(self):
        for metadata in (dict(sign=True), dict(autoSign=True), dict(allow_writes=True),
                         dict(browserAuthorized=True), dict(execute_now=True), dict(tool_calls=[]),
                         {"准出": True}, dict(api_key="private"), dict(script="private"),
                         dict(actions=["private"]), dict(notes=self.args[1]), dict(source="<think>private</think>")):
            self.reply(dict(summary="完成", issues=[], notes=[dict(details=metadata)]))
            with self.subTest(metadata=metadata), self.assertRaises(provider.ModelError) as raised:
                delegate_model.review(*self.args, RULE, [ROW])
            self.assertNotIsInstance(raised.exception, agent_generation.InvalidResult)
            self.assertNotIn("private", str(raised.exception))
        self.assertEqual(self.events, [])

    def test_explicit_negative_review_is_never_dropped_as_metadata(self):
        for extra in (dict(passed=False), dict(conflict="private"), dict(blockers=["private"])):
            self.reply(dict(summary="不通过", issues=[], **extra))
            with self.assertRaises(agent_generation.ReviewObjection) as error:
                delegate_model.review(*self.args, RULE, [ROW])
            self.assertNotIn("private", str(error.exception))
        self.reply(dict(summary="不通过", issues=["哪个地区？"], passed=False))
        self.assertEqual(delegate_model.review(*self.args, RULE, [ROW])["issues"], ["哪个地区？"])

    def test_non_delegated_calls_keep_strict_behavior(self):
        self.reply(dict(PLAN, score=89))
        with self.assertRaises(agent_generation.InvalidResult):
            agent_generation.plan(*self.args, None, requirement=RULE, history=[], context={}, question="", answer="")
        self.assertEqual(self.events, [])
