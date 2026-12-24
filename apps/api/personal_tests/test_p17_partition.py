"""Exercise field failures through the real parallel planner, strategy nodes and report gate."""
from collections import Counter
import unittest
from unittest.mock import patch

from apps.api.app.personal import cycle_events, cycle_service, cycle_ui, model_diagnostics, skill_registry
from apps.api.personal_tests import (test_delegate_p14 as design, test_delegate_p15 as strategy,
                                    test_delegate_planning_batches as batches)


class Diagnostics:
    def diagnostics(self):
        with self.f.ws.transaction() as db:
            events = cycle_events.events(db, self.f.id, limit=5000)
            items = model_diagnostics.history(db, self.f.id)
        self.assertNotIn("private-field-value", str(events))
        for item in items:
            self.assertTrue(any(e["activity_id"] == item["activity_id"] and item["path"] in e["text"]
                                for e in events))
        return items


class ParallelRecovery(Diagnostics, unittest.TestCase):
    def setUp(self):
        self.plan = batches.ParallelDesign()
        self.addCleanup(self.plan.doCleanups)
        self.plan.setUp()
        self.f = self.plan.flow

    def test_field_retry_preserves_successful_batches_and_survives_pause(self):
        def proposal(ids, user, result, attempt):
            if 10 in ids:
                if attempt == 1:
                    result["points"][1]["execute_now"] = True
                    self.f.action("pause")
                else:
                    self.assertIn("$.points[1].execute_now", user["feedback"])
                    self.assertNotIn("private-field-value", user["feedback"])
            else:
                self.assertNotIn("feedback", user)
                result["points"][0]["analysis"] = "private-field-value"
        self.plan.on_plan = proposal
        self.f.start()
        paused = self.f.run_once("paused")
        self.assertEqual([b["status"] for b in paused["delegation"]["planning_batches"]],
                         ["completed", "retrying", "completed"])
        self.f.visit.assert_not_called()
        self.f.service = cycle_service.CycleService(self.f.ws)
        self.f.action("resume")
        detail = self.f.run_once("awaiting_signoff")
        self.assertEqual(Counter(p[0] for p in self.plan.planned), {1: 1, 9: 2, 17: 1})
        self.assertEqual(detail["runs"][0]["report"]["passed"], 17)
        self.assertFalse(detail["allow_writes"])
        items = self.diagnostics()
        self.assertTrue(any(i["action"] == "filtered" and i["path"] == "$.points[0].analysis" for i in items))
        self.assertTrue({"retry", "recovered"} <= {i["action"] for i in items
                                                    if i["path"] == "$.points[1].execute_now"})

    def test_bad_proposal_is_bound_only_after_rechecking_single_ac(self):
        def proposal(ids, user, result, attempt):
            if 11 in ids:
                result["points"].reverse()
                result["points"][0].update(execute_now=True)
        self.plan.on_plan = proposal
        self.f.start()
        detail = self.f.run_once("blocked")
        d = detail["delegation"]
        self.assertEqual(d["questions"], [])
        self.assertEqual(d["stage"], "execution", d["issue"])
        self.assertEqual(d["scenarios"][10]["code"], "planning_field")
        self.assertIn("$.points[0].execute_now", d["scenarios"][10]["reason"])
        self.assertEqual([s["id"] for s in d["scenarios"] if s["status"] != "ready"], ["AC-011"])
        self.assertEqual(Counter(tuple(p) for p in self.plan.planned),
                         {tuple(range(1, 9)): 1, tuple(range(9, 17)): 2, (17,): 1,
                          **{(i,): 1 for i in range(9, 17)}})
        self.assertCountEqual([c["basis"] for c in detail["cases"]], self.plan.rules[:10] + self.plan.rules[11:])
        self.assertEqual(self.f.visit.call_count, 16)
        self.assertFalse(detail["runs"][0]["report"]["eligible"])
        self.assertTrue(any(i["action"] == "isolated" and "AC-011" in i["reason"] for i in self.diagnostics()))

    def test_shape_repair_cannot_turn_a_rejected_command_into_a_fallback(self):
        def proposal(ids, user, result, attempt):
            if 17 in ids and attempt == 1:
                result["execute_now"] = True
            elif 17 in ids or (9 in ids and attempt == 1):
                result["points"] = None
        self.plan.on_plan = proposal
        self.f.start()
        detail = self.f.run_once("blocked")
        self.assertEqual(Counter(p[0] for p in self.plan.planned), {1: 1, 9: 2, 17: 2})
        self.assertEqual(detail["delegation"]["scenarios"][16]["code"], "planning_field")
        self.assertEqual(self.f.visit.call_count, 16)
        self.assertTrue({"retry", "recovered", "isolated"} <=
                        {i["action"] for i in self.diagnostics() if i["path"] == "$.points"})

    def test_real_question_from_peer_always_reaches_independent_review(self):
        def proposal(ids, user, result, attempt):
            if 17 in ids:
                result["points"][0]["execute_now"] = True
            if 1 in ids:
                result["questions"] = ["AC-001 缺少实际业务状态，请明确适用范围。"]
        self.plan.on_plan = proposal
        self.f.start()
        detail = self.f.run_once("blocked")
        d = detail["delegation"]
        self.assertEqual(len(self.f.decision_calls), 1)
        self.assertEqual(d["pending_decisions"][0]["criteria"], ["AC-001"])
        self.assertEqual(len(d["questions"]), 1)
        self.assertEqual(self.plan.planned.count([17]), 2)
        self.f.visit.assert_not_called()

    def test_failed_small_plan_uses_same_budget_without_replaying_siblings(self):
        self.plan.scope(3)
        def proposal(ids, user, result, attempt):
            if 2 in ids:
                result["points"][0]["execute_now"] = True
        self.plan.on_plan = proposal
        self.f.start()
        detail = self.f.run_once("blocked")
        self.assertEqual(Counter(tuple(p) for p in self.plan.planned),
                         {(1, 2, 3): 2, (1,): 1, (2,): 1, (3,): 1})
        self.assertEqual(detail["delegation"]["scenarios"][1]["code"], "planning_field")
        self.assertEqual(self.f.visit.call_count, 2)
        self.assertFalse(detail["runs"][0]["report"]["eligible"])

    def test_disabling_repair_stops_without_any_new_model_or_execution_calls(self):
        self.plan.on_plan = lambda ids, user, result, attempt: result.update(execute_now=True)
        with self.f.ws.transaction(write=True) as db:
            version = skill_registry.snapshot(db, self.f.pid)["case-repair"]
            skill_registry.configure(db, self.f.pid, "case-repair", version=version, enabled=False)
        self.f.start()
        d = self.f.run_once("blocked")["delegation"]
        self.assertEqual(len(self.plan.planned), 3)
        self.assertIn("$.execute_now", d["issue"])
        self.f.visit.assert_not_called()


class StrategyRecovery(Diagnostics, unittest.TestCase):
    def setUp(self):
        self.plan = design.StrategyFlow()
        self.addCleanup(self.plan.doCleanups)
        self.plan.setUp()
        self.f = self.plan.f
        self.plan.rules = [design.READ, strategy.REFRESH, strategy.QUERY]
        self.browser = self.enterContext(patch("apps.api.app.personal.cycle_ui_runner.execute",
                                               side_effect=self.browser_result))

    def browser_result(self, origin, case, progress, **kwargs):
        self.assertFalse(kwargs["allow_writes"])
        self.assertEqual(case["basis"], strategy.REFRESH)
        steps = [dict(index=i, method="UI", action=op["action"], source_step=op["source_step"],
                      path=cycle_ui.logical_path(op), status="passed", actual="符合", expected="检查", duration_ms=1)
                 for i, op in enumerate(case["steps"], 1)]
        for step in steps:
            progress(step)
        return dict(status="passed", case_id=case["case_id"], steps=steps, duration_ms=3, summary="符合")

    def test_invalid_strategy_splits_by_reviewed_id_without_using_reordered_proposal(self):
        def propose(user):
            ids = [i["id"] for i in user["strategy_items"]]
            if len(ids) == 1:
                self.assertIn("$.strategies[0].execute_now", user["feedback"])
            result = []
            if "AC-003" in ids:
                result.append(dict(strategy.strategy("AC-003"), execute_now=True))
            if "AC-002" in ids:
                result.append(strategy.strategy("AC-002", "刷新", "新进度"))
            return result
        self.plan.design = propose
        self.plan.start()
        detail = self.f.run_once("blocked")
        d = detail["delegation"]
        self.assertEqual([[i["id"] for i in u["strategy_items"]] for u in self.plan.proposals],
                         [["AC-002", "AC-003"], ["AC-002"], ["AC-003"]])
        self.assertEqual(d["questions"], [])
        self.assertEqual(d["scenarios"][2]["code"], "strategy_field")
        self.assertEqual(d["scenarios"][1]["status"], "ready")
        self.assertEqual(self.plan.scan.call_count, 1)
        self.browser.assert_called_once()
        self.assertFalse(detail["runs"][0]["report"]["eligible"])
        self.assertTrue({"retry", "isolated", "recovered"} <= {i["action"] for i in self.diagnostics()})

    def test_dangerous_field_never_enters_local_replanning(self):
        self.plan.design = lambda user: [dict(strategy.strategy("AC-002"), script="private-field-value"),
                                         strategy.strategy("AC-003")]
        self.plan.start()
        detail = self.f.run_once("blocked")
        self.assertEqual(len(self.plan.proposals), 1)
        self.assertFalse(detail["cases"])
        self.assertNotIn("private-field-value", str(detail))
        self.assertTrue(any(i["action"] == "blocked" and i["path"] == "$.strategies[0].script"
                            for i in self.diagnostics()))
        self.f.visit.assert_not_called()

    def test_second_reply_cannot_hide_a_previously_unresolved_objection(self):
        def propose(user):
            second = dict(strategy.strategy("AC-003"), execute_now=True)
            if len(self.plan.proposals) == 1:
                return [dict(id="AC-002", verdict="missing", reason="适用哪种业务状态？"), second]
            return [strategy.strategy("AC-002", "刷新", "新进度"), second]
        self.plan.design = propose
        self.plan.start()
        detail = self.f.run_once("blocked")
        self.assertEqual(len(self.plan.proposals), 2)
        self.assertFalse(detail["cases"])
        self.assertFalse(any(i["action"] == "isolated" for i in self.diagnostics()))
        self.f.visit.assert_not_called()
