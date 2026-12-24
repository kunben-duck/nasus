"""Exercise real plan validation and fallback classification without contacting a model."""
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from apps.api.app.personal import agent_generation as generation, agent_model, delegate_model, node_output, provider
from apps.api.personal_tests.test_delegate_model import CASE, PLAN, POINT, RULE


class PlanFieldTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        recorder = node_output.Recorder("plan-3", lambda **event: self.events.append(event))
        recorder.protect("private-key")
        self.enterContext(recorder.bind())
        self.call = self.enterContext(patch.object(agent_model, "_complete"))

    def plan(self, data, history=None):
        raw = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)
        self.call.return_value = SimpleNamespace(content=raw, tool_calls=[])
        return delegate_model.plan(None, "private-key", RULE, history or [], {})

    def test_large_stringified_points_keep_all_items_and_publish_counts_only(self):
        points = [dict(POINT, title=f"场景{i}") for i in range(73)]
        data = dict(PLAN, points=points)
        self.assertEqual(self.plan(data), data)
        self.assertEqual(self.events, [])
        self.assertEqual(self.plan(dict(data, points=json.dumps(points))), data)
        event, = self.events
        self.assertEqual((event["activity_id"], event["kind"]), ("plan-3", "progress"))
        self.assertIn("73 项", event["text"])
        self.assertNotIn("场景", str(event))
        self.assertNotIn(RULE, str(event))
        self.assertEqual(self.call.call_count, 2)

    def test_singletons_keep_aliases_questions_and_pinned_history(self):
        result = self.plan(dict(test_points=POINT, questions='["需保留的问题"]', revisions=[], reuse=[]))
        self.assertEqual(result, dict(PLAN, questions=["需保留的问题"]))
        self.assertIn("单个对象", self.events[-1]["text"])
        self.assertEqual(self.plan(dict(PLAN, questions='["需保留的问题"]', passed=False)), result)
        saved = dict(case_id="A", confirmed=True, revision=2, content=CASE)
        reuse = dict(case_id="A", reason="历史覆盖", source=RULE)
        result = self.plan(dict(PLAN, points=[], reuse=json.dumps(reuse)), [saved])
        self.assertEqual(result["reuse"], [reuse])
        self.assertNotIn("需保留的问题", str(self.events))

    def test_only_isolated_points_shape_errors_permit_rebuild(self):
        for points, hint in [(None, "实际为null"), ("private", "实际为字符串"),
                             ([POINT, 12], "应为对象"), ([{"title": "private"}], "缺少 $.points[0].source"),
                             ([dict(POINT, title="x" * 2001)], "实际 2001 字")]:
            with self.subTest(hint=hint), self.assertRaises(generation.PlanFormatError) as exc:
                self.plan(dict(PLAN, points=points))
            self.assertIn(hint, str(exc.exception))
            self.assertIn("$.points", str(exc.exception))
            self.assertNotIn("private", str(exc.exception))
        self.assertEqual(self.events, [])

    def test_no_rebuild_on_partial_objects_decisions_objections_or_alias_conflicts(self):
        for delta in [dict(questions=["private"]), dict(revisions=[{}]), dict(reuse=[{}]), dict(reuse=None),
                      dict(questions=["private"] * 6), dict(test_points=[POINT]), dict(extra="private"),
                      dict(points=[dict(POINT, source=dict(error="private"))]), dict(points='[{"title": "private"'),
                      dict(points='[{"title":"private","title":"other","source":"片段"}]'),
                      dict(points=[dict(POINT, points=[POINT])]), dict(points=[dict(POINT, questions=["private"])]),
                      dict(points=dict(POINT, more=[POINT])), dict(points=dict(POINT, notes={"reuse": [POINT]})),
                      dict(points=[json.dumps({"reuse": [POINT]})])]:
            with self.subTest(delta=delta), self.assertRaises(generation.InvalidResult) as exc:
                self.plan(dict(PLAN, points=None) | delta)
            self.assertNotIsInstance(exc.exception, (generation.PlanFormatError, generation.UnboundPoints))
            self.assertNotIn("private", str(exc.exception))
            if len(delta.get("questions", [])) == 6:
                self.assertIn("实际 6 项，最多 5 项", str(exc.exception))
        for field in PLAN:
            with self.subTest(missing=field), self.assertRaises(generation.InvalidResult) as exc:
                self.plan({key: value for key, value in dict(PLAN, points=None).items() if key != field})
            self.assertNotIsInstance(exc.exception, generation.PlanFormatError)
        self.assertEqual(self.events, [])

    def test_encoded_data_rechecked_before_projection_or_recovery(self):
        for points in [json.dumps([dict(POINT, authorization="private")]),
                       json.dumps([dict(POINT, script="private")]),
                       '[{"source":"\\u003cthink\\u003eprivate","title":"test"}]',
                       '[{"title":"private-\\u006bey","title":"other","source":"片段"}]']:
            with self.subTest(points=points), self.assertRaises(provider.ModelError) as exc:
                self.plan(dict(PLAN, points=points))
            self.assertNotIsInstance(exc.exception, generation.InvalidResult)
            self.assertNotIn("private", str(exc.exception))
        for data in [dict(PLAN, points=None, questions="[]", passed=False), dict(PLAN, points=None, error="private"),
                     dict(PLAN, points=json.dumps([dict(POINT, conflict="private")])),
                     dict(PLAN, points=dict(POINT, notes={"valid": False}))]:
            with self.subTest(data=data), self.assertRaises(generation.ReviewObjection):
                self.plan(data)
        self.assertEqual(self.events, [])

    def test_schema_repairs_never_apply_to_chat_or_override_original_evidence(self):
        with self.assertRaises(generation.InvalidResult):
            self.plan(dict(PLAN, points=dict(POINT, source="private")))
        self.call.return_value = SimpleNamespace(content=json.dumps(dict(PLAN, points=POINT)), tool_calls=[])
        with self.assertRaises(generation.InvalidResult):
            generation.plan(None, "k", None, requirement=RULE, question="", answer="", context={}, history=[])
