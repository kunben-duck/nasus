"""A live case table, candidate features and their immutable review trail."""
import json
import unittest
from unittest.mock import patch

from apps.api.app.personal import agent_store, case_output, node_store, provider
from apps.api.app.personal.agent_artifacts import Decision
from apps.api.app.personal.storage import Conflict
from apps.api.personal_tests import test_agent_delivery as fixture
from apps.api.personal_tests.test_delivery_output import batch


class CaseOutputTests(unittest.TestCase):
    def setUp(self):
        self.flow = fixture.DeliveryTests()
        self.addCleanup(self.flow.doCleanups)
        self.flow.setUp()

    def events(self, kind):
        with self.flow.ws.transaction() as db:
            return [e for e in node_store.events(db, self.flow.tid, limit=500) if e["kind"] == kind]

    def payloads(self, kind):
        return [json.loads(e["detail"]) for e in self.events(kind + ".updated")]

    def draft(self):
        self.flow.queue = ["design_tests", fixture.outline(), fixture.batch()]
        result = self.flow.submit()
        self.assertEqual(result["status"], "ready", result["error"])
        return result["delivery"]["drafts"][0]["id"]

    def decide(self, target, action, **extra):
        command = Decision(revision=self.flow.detail()["revision"], target=target, action=action, **extra)
        send = self.flow.service.dispatch
        key = f"{action}-{command.revision}"
        receipt = send(key, command, self.flow.tid)
        self.assertEqual(send(key, command, self.flow.tid), receipt)

    def test_each_batch_hands_off_to_its_own_node_before_next_model_reply(self):
        observed = []

        def second_batch(body):
            observed.append((self.payloads("case"), self.payloads("script")))
            return {"role": "assistant", "content": json.dumps(batch(4))}

        points = [dict(fixture.POINT, title=f"回读测试点 {i}") for i in range(1, 5)]
        self.flow.queue = ["design_tests", fixture.outline(points), batch(1, 2, 3), second_batch]
        result = self.flow.submit()
        self.assertEqual(result["status"], "ready", result["error"])
        self.assertEqual(len(self.flow.sent), 4)
        cases = self.payloads("case")
        scripts = self.payloads("script")
        self.assertEqual(observed, [(cases[:3], scripts[:3])])
        self.assertEqual(len(cases), 4)
        self.assertEqual([c["id"] for c in cases], [d["id"] for d in result["delivery"]["drafts"]])
        self.assertEqual([c["id"] for c in cases], [s["id"] for s in scripts])
        self.assertEqual(scripts[0]["before"], "")
        self.assertIn("When 访问新地址\n    Then 打开文章", scripts[0]["after"])
        self.assertNotIn(fixture.RULE, str(cases + scripts))
        starts = [e for e in self.events("activity.started") if e["role"] in ("script", "generator")]
        plan, group1, script1, group2, script2 = [e["activity_id"] for e in starts]
        links = {e["activity_id"]: json.loads(e["detail"])["requires"] for e in self.events("activity.dependencies")}
        self.assertEqual(links[group1], [plan])
        self.assertEqual(links[script1], [group1])
        self.assertEqual(links[group2], [group1])
        self.assertEqual(links[script2], [group2])
        self.assertEqual([e["activity_id"] for e in self.events("script.updated")], [script1] * 3 + [script2])

    def test_edit_confirm_after_followup_preserves_origin_and_prior_assertions(self):
        target = self.draft()
        original, = self.events("case.updated")
        self.flow.service.dispatch("follow-up", agent_store.Message(
            revision=self.flow.detail()["revision"], message="还有其他问题吗"), self.flow.tid)
        self.flow.queue = [lambda _: {"role": "assistant", "content": "没有补充"}]
        self.assertTrue(self.flow.service.process_next())
        self.assertNotEqual(original["turn_id"], self.flow.detail()["turn_id"])
        edited = dict(fixture.CASE, title="标题拒绝后回读", steps=[
            {"action": "输入超长标题并保存", "expected": "拒绝保存"},
            {"action": "重新打开文章", "expected": "原标题保持不变"},
        ])
        self.decide(target, "edit", content=edited)
        self.decide(target, "confirm")
        rows = self.events("case.updated")
        self.assertEqual(rows[0], original)
        self.assertEqual({e["run_id"] for e in rows}, {original["run_id"]})
        self.assertEqual({e["turn_id"] for e in rows}, {original["turn_id"]})
        cases = self.payloads("case")
        self.assertEqual([(c["state"], c["version"]) for c in cases], [("draft", 1), ("draft", 2), ("confirmed", 2)])
        self.assertTrue(cases[-1]["number"].startswith("TC-"))
        first, second = self.payloads("script")
        self.assertEqual(first["after"], second["before"])
        self.assertEqual(second["version"], 2)
        self.assertIn("Then 拒绝保存", second["after"])
        self.assertIn("Then 原标题保持不变", second["after"])
        with self.assertRaises(Conflict):
            self.decide(target, "reject")
        self.assertEqual(self.events("case.updated"), rows)

    def test_revision_diff_uses_historical_case_and_rejection_keeps_original(self):
        target = self.draft()
        self.decide(target, "confirm")
        base = self.flow.detail()["delivery"]["drafts"][0]
        first, = self.payloads("script")
        revision = dict(fixture.CASE, steps=[{"action": "访问新地址", "expected": "显示新标题"}])
        self.flow.queue = ["design_tests", {"questions": [], "points": [], "reuse": [], "revisions": [{
            "reason": "新要求", "case_id": base["case_id"], "source": "显示新标题", "content": revision,
        }]}, "design_tests"]
        self.flow.tid = self.flow.service.dispatch("revision-task", agent_store.Start(
            project="文章", message="新地址回读显示新标题", mode="staged", intent="design"))["id"]
        self.assertTrue(self.flow.service.process_next())
        self.assertEqual(self.payloads("case"), [])
        self.assertEqual(self.payloads("script"), [])
        scope = self.flow.detail()["delivery"]["scopes"][0]
        self.decide(scope["id"], "scope", points=scope["points"])
        self.assertTrue(self.flow.service.process_next())
        changed, = self.payloads("script")
        self.assertEqual(changed["before"], first["after"])
        self.assertEqual(changed["version"], 2)
        self.assertIn("Then 显示新标题", changed["after"])
        self.decide(changed["id"], "reject")
        self.assertEqual(self.payloads("case")[-1]["state"], "rejected")
        self.assertEqual(len(self.payloads("script")), 1)
        self.flow.queue = ["design_tests", {"questions": [], "points": [], "revisions": [], "reuse": [{
            "case_id": base["case_id"], "reason": "匹配原需求", "source": fixture.RULE}]}]
        self.flow.tid = self.flow.service.dispatch("reuse-task", agent_store.Start(
            project="文章", message=fixture.RULE, intent="design"))["id"]
        self.assertTrue(self.flow.service.process_next())
        reused, = self.payloads("case")
        self.assertEqual((reused["state"], reused["version"]), ("reuse", 1))
        self.assertEqual(reused["steps"], fixture.CASE["steps"])

    def test_retry_recovers_interrupted_handoff_without_new_drafts_or_model_calls(self):
        self.flow.queue = ["design_tests", fixture.outline(), fixture.batch()]
        with patch.object(case_output, "handoff", side_effect=[None, provider.ModelError("交接中断")]):
            result = self.flow.submit()
        self.assertEqual(result["status"], "failed")
        draft, = result["delivery"]["drafts"]
        original, = self.events("case.updated")
        self.assertEqual(self.payloads("script"), [])
        self.flow.service.dispatch("retry-handoff", agent_store.Action(
            revision=result["revision"], action="retry"), self.flow.tid)
        self.assertTrue(self.flow.service.process_next())
        result = self.flow.detail()
        self.assertEqual(result["status"], "ready", result["error"])
        self.assertEqual(result["delivery"]["drafts"], [draft])
        self.assertEqual(len(self.flow.sent), 3)
        restored, = self.events("script.updated")
        self.assertEqual(restored["item_id"], draft["id"])
        self.assertNotEqual(restored["run_id"], original["run_id"])
        self.assertEqual(self.events("case.updated")[0], original)

    def test_unchanged_fields_remain_masked_after_review(self):
        batch_data = fixture.batch()
        content = batch_data["items"][0]["cases"][0] = dict(fixture.CASE, precondition="offline")
        self.flow.queue = ["design_tests", fixture.outline(), batch_data]
        result = self.flow.submit()
        target = result["delivery"]["drafts"][0]["id"]
        self.decide(target, "edit", content=dict(content, title="新的用例标题"))
        self.assertNotIn("offline", str(self.payloads("case") + self.payloads("script")))
        self.assertEqual(self.payloads("case")[-1]["title"], "新的用例标题")

    def test_redaction_multiline_and_invalid_batch(self):
        target = self.draft()
        self.decide(target, "edit", content=dict(fixture.CASE, title="第一行\nScenario: 不能注入",
                                                precondition="token: hidden-value"))
        self.assertNotIn("hidden-value", str(self.payloads("case") + self.payloads("script")))
        script = self.payloads("script")[-1]["after"]
        self.assertNotIn("\nScenario: 不能注入", script)
        points = [dict(fixture.POINT, title=f"回读测试点 {i}") for i in range(1, 5)]
        self.flow.tid = self.flow.service.dispatch("invalid-task", agent_store.Start(
            project="文章", message=fixture.RULE, intent="design"))["id"]
        self.flow.queue = ["design_tests", fixture.outline(points), batch(1, 2, 3), batch(1)]
        self.assertTrue(self.flow.service.process_next())
        self.assertEqual(self.flow.detail()["status"], "failed")
        self.assertEqual(len(self.payloads("case")), 3)
        self.assertEqual(len(self.payloads("script")), 3)
