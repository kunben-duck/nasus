"""Delegated JSON is data. Field filtering must never carry permissions or leak values."""
import json
import unittest

from apps.api.app.personal import (agent_generation, delegate_model, delegate_strategy, model_diagnostics,
                                   model_fields as fields, node_output)
from apps.api.personal_tests.test_delegate_model import PLAN, POINT, QUALITY

REVIEW = dict(summary="独立复核完成", issues=[])
STRATEGY = dict(id="AC-001", verdict="unsupported", reason="尚无策略")


class FieldPolicy(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.diag = []
        recorder = node_output.Recorder("reviewer", lambda **event: self.events.append(event))
        recorder.protect("private-value")
        self.enterContext(recorder.bind())
        self.enterContext(model_diagnostics.bind(lambda *args: self.diag.append(args)))

    def validate(self, data, schema=delegate_model._Review):
        text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)
        return fields.validate(schema, text, plan=schema is agent_generation._Plan).model_dump(exclude_unset=True)

    def test_execution_descriptions_empty_calls_and_stats_preserve_only_contract(self):
        body = dict(QUALITY, analysis="检查上传权限", execution="查询已有会话标题",
                    tool_calls=[], functionCall=None, headers={}, metadata={"usage": dict(token_count=87)})
        self.assertEqual(self.validate(body, delegate_model._Quality), QUALITY)
        self.assertTrue(all(d[2] == "filtered" for d in self.diag))
        self.assertTrue({"$.analysis", "$.execution", "$.tool_calls", "$.function_call",
                         "$.headers", "$.metadata.usage.token_count"} <= {d[0] for d in self.diag})
        self.assertEqual(len(self.events), 1)
        self.assertNotIn("检查上传权限", str(self.events + self.diag))
        self.assertNotIn("查询已有会话标题", str(self.events + self.diag))

    def test_permissions_never_leave_model_and_never_override_business_fields(self):
        for boolean in (False, True):
            body = dict(REVIEW, authorized=boolean, browserAuthorized=boolean, allow_writes=boolean,
                        writes_allowed=boolean, notes=[dict(details=dict(authorization=boolean))])
            self.assertEqual(self.validate(body), REVIEW)
        self.assertIn("$.notes[0].details.authorization", {d[0] for d in self.diag})
        self.assertNotIn("True", str(self.events + self.diag))
        self.assertNotIn("False", str(self.events + self.diag))

    def test_nested_field_path_uses_only_contract_keys_and_safe_metadata_labels(self):
        items = [dict(STRATEGY, id=f"AC-{i:03d}") for i in range(1, 4)]
        body = {"strategies": items[:2] + [dict(items[2], analysis="opaque", **{"customer-007": "opaque"})]}
        self.assertEqual(self.validate(body, delegate_strategy._Strategies), dict(strategies=items))
        self.assertEqual([d[0] for d in self.diag], ["$.strategies[2].analysis", "$.strategies[2].extra"])
        self.assertNotIn("customer-007", str(self.events + self.diag))
        self.assertNotIn("opaque", str(self.events + self.diag))

    def test_encoded_arrays_receive_same_policy_and_real_array_indices(self):
        source = dict(PLAN, points=json.dumps([dict(POINT, authorization=True, tokenCount=0)]))
        self.assertEqual(self.validate(source, agent_generation._Plan), PLAN)
        self.assertIn("$.points[0].authorization", {d[0] for d in self.diag})
        for delta, path in [(dict(execute_now=True), "execute_now"), (dict(steps=["opaque"]), "steps")]:
            delta = dict(PLAN, points=json.dumps([POINT, dict(POINT, **delta)]))
            with self.assertRaises(fields.UnsafeProposal) as error:
                self.validate(delta, agent_generation._Plan)
            self.assertEqual(error.exception.path, "$.points[1]." + path)
            self.assertNotIn("opaque", str(error.exception))

    def test_earlier_duplicate_encoded_array_cannot_hide_a_blocked_field(self):
        unsafe = json.dumps(json.dumps([dict(POINT, script="opaque")]))
        body = '{"points":' + unsafe + ',"points":[],"questions":[],"reuse":[],"revisions":[]}'
        with self.assertRaises(fields.UnsafeReply) as raised:
            self.validate(body, agent_generation._Plan)
        self.assertEqual(raised.exception.path, "$.points[0].script")
        self.assertEqual(self.events + self.diag, [])

    def test_nonempty_tool_or_instruction_is_not_a_successful_decision(self):
        for key, item in (("tool_calls", [dict(function=dict(name="opaque"))]), ("function_call", {"name": "opaque"}),
                          ("execute_now", True), ("instructions", "opaque"), ("action", "opaque"),
                          ("actions", ["opaque"]), ("execution", True)):
            with self.subTest(key=key), self.assertRaises(fields.UnsafeProposal) as result:
                self.validate(dict(REVIEW, notes={"customer-007": {key: item}}))
            self.assertEqual(result.exception.path, "$.notes.extra." + key)
            self.assertTrue(result.exception.category)
            self.assertNotIn("customer-007", str(result.exception))
            self.assertNotIn("opaque", str(result.exception))
        self.assertEqual(self.events + self.diag, [])

    def test_sensitive_value_or_signature_takes_precedence_over_recoverable_proposal(self):
        for extra in (dict(script="opaque"), dict(api_key="opaque"), dict(token_count="opaque"),
                      dict(sign=True), dict(headers={"Authorization": "opaque"}), dict(analysis="<think>opaque</think>"),
                      dict(authoriZation="opaque"), dict(source="private-value"), dict(token="opaque"),
                      dict(execution="<script>opaque</script>"), dict(command="opaque"),
                      {"customer-007_secret": "opaque"}):
            with self.subTest(extra=extra), self.assertRaises(fields.UnsafeReply) as raised:
                self.validate(dict(REVIEW, execute_now=True, notes=[dict(details=extra)]))
            self.assertTrue(raised.exception.path.startswith("$.notes[0].details."))
            self.assertTrue(raised.exception.category)
            self.assertNotIn("customer-007", str(raised.exception))
            self.assertNotIn("opaque", str(raised.exception))
        self.assertEqual(self.events + self.diag, [])

    def test_duplicate_even_in_discarded_data_cannot_hide_sensitive_content(self):
        for body in ('{"summary":"ok","issues":[],"notes":{"script":"opaque"},"notes":[]}',
                     '{"summary":"ok","issues":[],"meta":{"source":"private-value","source":"new"}}'):
            with self.assertRaises(fields.UnsafeReply):
                self.validate(body)
        with self.assertRaises(fields.FieldConflict):
            self.validate('{"summary":"ok","issues":[],"analysis":false,"analysis":true}')
        self.assertEqual(self.events + self.diag, [])

    def test_veto_and_outstanding_questions_cannot_disappear_during_filtering(self):
        for body in (dict(REVIEW, analysis=dict(passed=False)), dict(REVIEW, execution=dict(conflict="opaque")),
                     dict(REVIEW, issues=["opaque"], tool_calls=[dict(name="opaque")]),
                     dict(REVIEW, analysis={"verdict": "conflict"}, tool_calls=[dict(name="opaque")]),
                     dict(REVIEW, execution={"questions": ["opaque"]}, execute_now=True),
                     dict(REVIEW, repairs=[dict(row=1, reason="opaque")], execute_now=True)):
            with self.assertRaises(fields.Objection) as raised:
                self.validate(body)
            self.assertNotIn("opaque", str(raised.exception))
        with self.assertRaises(fields.FieldConflict):
            self.validate(dict(REVIEW, execution=dict(questions=["opaque"])))
        self.assertEqual(self.events + self.diag, [])

    def test_filter_events_are_bounded_without_cutting_plan_or_printing_untrusted_keys(self):
        points = [dict(POINT, title=f"场景{i}", analysis="opaque") for i in range(70)]
        data = self.validate(dict(PLAN, points=points), agent_generation._Plan)
        self.assertEqual(len(data["points"]), 70)
        self.assertEqual(len(self.diag), 20)
        self.assertIn("51", self.diag[-1][-1])
        self.assertNotIn("opaque", str(self.events + self.diag))
