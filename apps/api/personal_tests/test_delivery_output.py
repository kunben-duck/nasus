"""Run the real delivery graph with scripted replies and inspect its committed output."""
import json
import unittest
from unittest.mock import patch

from apps.api.app.personal import agent_regression, node_output, node_store
from apps.api.personal_tests import test_agent_delivery as fixture


def batch(*numbers):
    return {"items": [
        {"number": index, "cases": [dict(fixture.CASE, title=f"回读用例 {n}", precondition=f"存在文章 {n}")]}
        for index, n in enumerate(numbers, 1)
    ]}


class DeliveryOutputTests(unittest.TestCase):
    def setUp(self):
        self.flow = fixture.DeliveryTests()
        self.addCleanup(self.flow.doCleanups)
        self.flow.setUp()

    def events(self, kind):
        with self.flow.ws.transaction() as db:
            return [e for e in node_store.events(db, self.flow.tid) if e["kind"] == kind]

    def artifacts(self):
        return self.events("artifact.updated")

    def test_each_validated_batch_is_visible_before_the_next_call_returns(self):
        during = []

        def second_batch(body):
            during.append((self.artifacts(), self.flow.detail()["delivery"]["drafts"], body["stream"]))
            return {"role": "assistant", "content": json.dumps(batch(4))}

        points = [dict(fixture.POINT, title=f"测试点 {i}") for i in range(1, 5)]
        self.flow.queue = ["design_tests", fixture.outline(points), batch(1, 2, 3), second_batch]
        result = self.flow.submit()
        self.assertEqual(result["status"], "ready", result["error"])
        self.assertEqual(self.flow.sent, ["controller"] + ["generator"] * 3)
        (before, drafts, streaming), = during
        self.assertTrue(streaming)
        self.assertEqual(len(drafts), 3)
        plan, first, second = self.artifacts()
        self.assertEqual(before, [plan, first])
        self.assertEqual(len({e["activity_id"] for e in (plan, first, second)}), 3)
        for event in (plan, first, second):
            self.assertEqual(event["role"], "generator")
            self.assertEqual(event["parent_activity_id"], plan["parent_activity_id"])
            self.assertTrue(event["parent_activity_id"])
            self.assertNotIn(fixture.RULE, event["detail"])
            self.assertNotIn("存在文章", event["detail"])
        self.assertIn("测试点 1", plan["detail"])
        self.assertIn("3/4", first["text"])
        self.assertIn("4/4", second["text"])
        self.assertIn("1/2", first["label"])
        self.assertIn("2/2", second["label"])
        self.assertIn("回读用例 4", second["detail"])

    def test_failed_quality_check_keeps_only_the_previous_batch_visible(self):
        points = [dict(fixture.POINT, title=f"测试点 {i}") for i in range(1, 5)]
        self.flow.queue = ["design_tests", fixture.outline(points), batch(1, 2, 3), batch(1)]
        result = self.flow.submit()
        self.assertEqual(result["status"], "failed")
        self.assertEqual(len(result["delivery"]["drafts"]), 3)
        _, first = self.artifacts()
        self.assertIn("3/4", first["text"])

    def test_staged_plan_waits_for_confirmation(self):
        self.flow.queue = ["design_tests", fixture.outline()]
        result = self.flow.submit(mode="staged")
        self.assertEqual(result["status"], "ready", result["error"])
        plan, = self.artifacts()
        waiting, = self.events("activity.waiting")
        self.assertEqual(waiting["activity_id"], plan["activity_id"])
        self.assertIn("等待确认范围", waiting["text"])
        self.assertEqual(self.flow.sent, ["controller", "generator"])

    def test_requirement_event_omits_full_input(self):
        self.flow.queue = [lambda _: {"role": "assistant", "content": "", "tool_calls": [{
            "type": "function", "id": "doc", "function": {"name": "draft_requirement",
            "arguments": json.dumps({"content": fixture.RULE})}}]}]
        result = self.flow.submit()
        self.assertEqual(result["status"], "ready", result["error"])
        saved, = self.artifacts()
        self.assertIn("需求库", saved["text"])
        self.assertEqual(saved["detail"], "")
        self.assertNotIn(fixture.RULE, saved["text"] + saved["detail"])

    def test_change_confirmation_publishes_only_the_pending_notice(self):
        self.flow.queue = ["supplement_tests"]
        warning = agent_regression.ChangeConfirmation("旧基线已变化")
        with patch.object(agent_regression, "compare", side_effect=warning):
            result = self.flow.submit()
        self.assertEqual(result["delivery"]["change_warning"], str(warning))
        notice, = self.artifacts()
        waiting, = self.events("activity.waiting")
        self.assertEqual(waiting["activity_id"], notice["activity_id"])
        self.assertIn("已暂停", notice["text"])
        self.assertEqual(self.flow.sent, ["controller"])

    def test_unvalidated_output_is_absent_from_the_monitor(self):
        malformed = '{"points":[{"title":"incomplete-title"'

        def incomplete(_):
            node_output.delta(malformed)
            return {"role": "assistant", "content": malformed}

        self.flow.queue = ["design_tests", incomplete]
        result = self.flow.submit()
        self.assertEqual(result["status"], "failed")
        self.assertFalse(self.artifacts())
        with self.flow.ws.transaction() as db:
            events = node_store.events(db, self.flow.tid)
        self.assertNotIn("incomplete-title", str(events))
        self.assertIn("正在规划测试点", [e["text"] for e in events if e["role"] == "generator"])
        self.assertNotIn("个字符", str(events))
