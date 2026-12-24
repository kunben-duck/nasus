"""P20–P22. Recover unexecuted work without resetting the task or assuming additional consent."""
import json
import unittest
from unittest.mock import patch

from apps.api.app.personal import (controller_loop, cycle_service, cycle_store, delegate_design,
                                   delegate_flow, delegate_store, provider)
from apps.api.app.personal.storage import Conflict
from apps.api.personal_tests import test_delegate_p14, test_delegate_p15, test_dialogue_clarifications


class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.fixture = test_delegate_p14.StrategyFlow()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.f = self.fixture.f
        self.requests = []

    def routing(self, *answers):
        answers = iter(answers)

        def respond(url, key, body, on_delta=None):
            payload = json.loads(body["messages"][1]["content"])
            if "choices" not in payload:
                return self.fixture.transport(url, key, body, on_delta)
            self.assertNotIn("tools", body)
            self.assertEqual(set(payload), {"choices", "conditions"})
            self.requests.append(payload)
            value = next(answers)
            if isinstance(value, Exception):
                raise value
            text = json.dumps(value)
            on_delta(text)
            return dict(choices=[dict(message=dict(role="assistant", content=text), finish_reason="stop")])
        self.enterContext(patch.object(provider, "post_chat", side_effect=respond))

    def test_controller_chooses_direct_derivation_without_an_extra_visit(self):
        self.routing(dict(route="derive"))
        self.fixture.start(model_planning=True)
        result = self.f.run_once("blocked")
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(len(self.fixture.proposals), 1)
        self.fixture.scan.assert_not_called()
        self.assertFalse(result["allow_writes"])
        self.assertFalse(result["runs"][0]["report"]["eligible"])
        self.assertEqual(result["runs"][0]["report"]["passed"], 1)
        actions = result["delegation"]["agent_actions"]
        self.assertEqual([a["step"] for a in actions], list(range(1, len(actions) + 1)))
        self.assertIn("选择设计方案", [a["action"] for a in actions])
        self.assertEqual(actions[-1]["action"], "生成报告")

    def test_individual_design_is_checkpointed_and_never_drops_a_peer(self):
        self.routing(dict(route="individual"))
        self.fixture.rules.append("已有会话仅上传“备注.xlsx”后，原会话标题保持不变。")
        self.fixture.start(model_planning=True)
        result = self.f.run_once("blocked")
        self.assertIn("individual", self.requests[0]["choices"])
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.fixture.scan.call_count, 1)
        self.assertEqual([[s["id"] for s in i["strategy_items"]] for i in self.fixture.proposals],
                         [["AC-002"], ["AC-003"]])
        self.assertEqual(len(result["delegation"]["deferred_criteria"]), 2)
        self.assertEqual(self.f.visit.call_count, 1)

    def test_failed_direct_design_gets_new_observations_before_correction(self):
        self.routing(dict(route="derive"))
        self.fixture.rules = [test_delegate_p14.READ, test_delegate_p15.QUERY]
        self.fixture.scan.return_value = [dict(name="查询", role="button")]
        self.fixture.design = lambda user: [test_delegate_p15.strategy("AC-002", action="错误控件")]
        self.fixture.start(model_planning=True)
        result = self.f.run_once("blocked")
        self.assertEqual([item["observations"] for item in self.fixture.proposals],
                         [[], [dict(name="查询", role="button")]])
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.fixture.scan.call_count, 1)
        self.assertIn("补充只读探索", [item["action"] for item in result["delegation"]["agent_actions"]])
        self.assertEqual(result["runs"][0]["report"]["passed"], 1)
        self.assertFalse(result["runs"][0]["report"]["eligible"])

    def test_no_progress_never_dispatches_the_same_call_again(self):
        self.fixture.start()
        with patch.object(delegate_flow, "_analysis", side_effect=[None, AssertionError("重复评估")]) as analysis:
            result = self.f.run_once("blocked")
        self.assertEqual(analysis.call_count, 1)
        self.assertTrue(result["delegation"]["recovery_exhausted"])
        self.assertIn("停止重复调用", result["delegation"]["issue"])
        self.assertFalse(self.f.calls)
        self.f.visit.assert_not_called()

    def test_unavailable_route_falls_back_once(self):
        self.routing(dict(route="individual"))  # Requires multiple pending ACs.
        self.fixture.start(model_planning=True)
        result = self.f.run_once("blocked")
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(self.fixture.scan.call_count, 1)
        self.assertFalse(result["allow_writes"])
        self.assertEqual(len(result["runs"][0]["results"]), 1)

    def test_route_cannot_grant_itself_permissions(self):
        self.routing(dict(route="derive", allow_writes=True))
        self.fixture.start(model_planning=True)
        result = self.f.run_once("blocked")
        self.assertFalse(result["allow_writes"])
        self.assertEqual([call.args[1].method for call in self.f.visit.call_args_list], ["GET"])
        self.assertIn("$.allow_writes", [notice["path"] for notice in result["delegation"]["field_diagnostics"]])
        self.assertFalse(result["runs"][0]["report"]["eligible"])

    def test_route_cannot_submit_an_execution_instruction(self):
        self.routing(dict(route="derive", execute=True))
        self.fixture.start(model_planning=True)
        result = self.f.run_once("blocked")
        self.assertFalse(result["runs"][0]["results"])
        self.assertEqual(len(self.requests), 1)
        self.assertFalse(self.fixture.proposals)
        self.f.visit.assert_not_called()

    def test_unknown_controller_response_preserves_earlier_analysis_and_stops_before_io(self):
        self.routing(provider.ModelError("unknown", unknown=True), dict(route="inspect"))
        self.fixture.start(model_planning=True)
        stopped = self.f.run_once("blocked")
        self.assertTrue(stopped["delegation"]["response_unknown"])
        self.assertEqual(len(self.requests), 1)
        self.fixture.scan.assert_not_called()
        self.f.visit.assert_not_called()
        self.f.service = cycle_service.CycleService(self.f.ws)
        self.assertFalse(self.f.service.run_next())
        self.f.action("retry")
        result = self.f.run_once("blocked")
        self.assertEqual(self.requests[0], self.requests[1])
        self.assertEqual(self.fixture.scan.call_count, 1)
        self.assertEqual(self.f.calls.count("analysis"), 1)
        self.assertEqual(self.f.calls.count("planning"), 1)
        self.assertEqual(result["delegation"]["acceptance"], stopped["delegation"]["acceptance"][:1])
        self.assertEqual(result["runs"][0]["id"], stopped["runs"][0]["id"])

    def test_same_task_automatically_repairs_an_evidence_stop_before_any_manual_retry(self):
        # Simulate a designer reporting a technical binding failure in a new
        # task. All recovery, coverage checks, admission and execution are real.
        self.fixture.rules = [test_delegate_p14.READ]
        self.fixture.start()
        original = delegate_flow._planning
        seen = []

        def rejected(service, cycle, d, work, brief):
            if seen:
                return original(service, cycle, d, work, brief)
            seen.append(d["stage"])
            delegate_design.dependencies(service, cycle)
            d["scenarios"][0].update(status="blocked", code="expected_evidence", reason="未定位")
            d["strategies"] = [dict(id="AC-001", status="unsupported", source="model",
                                    attempts=2, history=[dict(attempt=2, code="expected_evidence",
                                                              reason="未定位", suggestion="核对原文")])]
            delegate_design.stop(d, work, "没有独立场景")

        with patch.object(delegate_flow, "_planning", side_effect=rejected):
            result = self.f.run_once("awaiting_signoff")
        d = result["delegation"]
        self.assertEqual(seen, ["planning"])
        self.assertEqual(self.f.calls, ["analysis", "review"])
        self.assertEqual([a["action"] for a in d["agent_actions"]].count("恢复已确认断言"), 1)
        self.assertEqual(d["strategies"][0]["attempts"], 3)
        self.assertEqual(d["strategies"][0]["history"][0]["attempt"], 2)
        self.assertFalse(d["questions"])
        self.assertEqual(len(result["runs"]), 1)
        self.f.visit.assert_called_once()

    def test_tampered_scope_cannot_execute_or_resume(self):
        self.fixture.start()
        with self.f.ws.transaction(write=True) as db:
            cycle = cycle_store.get(db, self.f.pid, self.f.id)
            self.assertEqual(cycle["_authorization"], delegate_store.authorization(cycle))
            cycle.update(allow_writes=True, prepare_sessions=True)
            cycle_store.save(db, cycle)
        result = self.f.run_once("stale")
        self.assertIn("授权记录", result["stale_reason"])
        self.assertNotIn("_authorization", result)
        self.assertEqual(self.f.calls, [])
        with self.assertRaises(Conflict):
            self.f.action("retry")
        self.f.visit.assert_not_called()

    def test_failed_binding_does_not_replace_altered_evidence_or_expand_authority(self):
        self.fixture.rules = [test_dialogue_clarifications.BRIEF]
        self.fixture.start(allow_writes=True, prepare_sessions=True)
        with self.f.ws.transaction(write=True) as db:
            test_dialogue_clarifications.snapshot(db, self.f)
            c = cycle_store.get(db, self.f.pid, self.f.id)
            c["delegation"]["acceptance"][0]["evidence"][0]["quote"] = "替换证据"
            cycle_store.save(db, c)
        self.f.action("retry")
        result = self.f.run_once("blocked")
        self.assertTrue(result["delegation"]["recovery_exhausted"])
        self.assertFalse(result["runs"][0]["report"])
        self.assertFalse(self.f.calls)
        with self.assertRaises(Conflict):
            self.f.action("retry")

    def test_agent_history_is_bounded(self):
        cycle = dict(delegation={})
        for _ in range(205):
            controller_loop.record(cycle, "核验", "复核")
        actions = cycle["delegation"]["agent_actions"]
        self.assertEqual((len(actions), actions[-1]["step"]), (160, 205))
