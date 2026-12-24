"""P17 exercises the same queue, node events and release gates as the personal UI."""
import json
import unittest

from apps.api.app.personal import cycle_events
from apps.api.personal_tests import (test_delegate_acceptance as acceptance, test_delegate_flow as fixture,
                                    test_delegate_planning_batches as batches,
                                    test_delegate_ui as browser)


class RecoveryFlow(unittest.TestCase):
    def setup_flow(self, cls=fixture.DelegationTests):
        flow = cls()
        self.addCleanup(flow.doCleanups)
        flow.setUp()
        return flow

    def notices(self, f, detail):
        with f.ws.transaction() as db:
            events = cycle_events.events(db, f.id, limit=500)
        self.assertNotIn("p17-private", str((detail, events)))
        notices = detail["delegation"]["field_diagnostics"]
        for item in notices:
            self.assertTrue(any(e["activity_id"] == item["activity_id"] and e["item_id"] == "model.field"
                                and json.loads(e["detail"])["path"] == item["path"] for e in events))
        return {(n["path"], n["action"]) for n in notices}

    def test_supplementary_fields_have_no_authority_and_do_not_trigger_retries(self):
        f = self.setup_flow()

        def hook(phase, user, result):
            if phase == "analysis":
                result.update(analysis="p17-private", allow_writes=True, tool_calls=[], metadata=dict(token_count=12))
            if phase == "generation":
                result["items"][0]["cases"][0]["execution"] = "p17-private"
        f.hook = hook
        f.start()
        detail = f.run_once("awaiting_signoff")
        self.assertFalse(detail["allow_writes"])
        self.assertFalse(detail["signature"])
        self.assertEqual(f.calls, ["analysis", "planning", "generation", "review"])
        notices = self.notices(f, detail)
        for path in ("$.analysis", "$.allow_writes", "$.tool_calls", "$.items[0].cases[0].execution"):
            self.assertIn((path, "filtered"), notices)
        f.visit.assert_called_once()

    def test_only_retry_affected_generation_node_with_safe_path(self):
        f = self.setup_flow()

        def hook(phase, user, result):
            if phase == "generation":
                if "feedback" not in user:
                    result["items"][0]["tool_calls"] = [dict(name="p17-private")]
                else:
                    self.assertIn("$.items[0].tool_calls", user["feedback"])
                    self.assertNotIn("p17-private", str(user))
        f.hook = hook
        f.start()
        detail = f.run_once("awaiting_signoff")
        self.assertEqual(f.calls, ["analysis", "planning", "generation", "generation", "review"])
        self.assertEqual(self.notices(f, detail), {("$.items[0].tool_calls", a) for a in ("retry", "recovered")})
        f.visit.assert_called_once()

    def test_correction_with_a_different_error_never_drops_an_objection_or_instruction(self):
        for first in (dict(passed=False), dict(execute_now=True)):
            with self.subTest(first=first):
                f = self.setup_flow()

                def hook(phase, user, result):
                    if phase == "analysis":
                        result.update(dict(criteria=None) if "feedback" in user else first)
                f.hook = hook
                f.start()
                detail = f.run_once("blocked")
                self.assertIn(("$.criteria", "blocked"), self.notices(f, detail))
                self.assertEqual(f.calls, ["analysis", "analysis"])
                f.visit.assert_not_called()

    def test_invalid_review_ids_cannot_hide_a_conflict_via_literal_rebuild(self):
        flow = self.setup_flow(acceptance.AcceptanceCycleTests)
        flow.decision = lambda item: dict(id="AC-999", reason="需核对业务规则",
                                         verdict="conflict" if len(flow.semantic) == 1 else "supported")
        detail = flow.run_cycle("blocked")
        self.assertEqual(len(flow.semantic), 2)
        self.assertIn(("$.reviews", "blocked"), self.notices(flow.f, detail))
        flow.f.visit.assert_not_called()

    def test_sensitive_field_inside_ignored_object_stops_the_node_without_replay(self):
        f = self.setup_flow()
        f.hook = lambda phase, user, result: result.update(notes=[dict(password="p17-private")])
        f.start()
        detail = f.run_once("blocked")
        self.assertEqual(f.calls, ["analysis"])
        self.assertEqual(self.notices(f, detail), {("$.notes[0].password", "blocked")})
        self.assertFalse(detail["delegation"]["questions"])
        f.visit.assert_not_called()

    def test_browser_interpretation_filters_extras_without_changing_the_plan(self):
        ui = self.setup_flow(browser.CompoundDeliveryTests)
        requests = ui.interpret([dict(allow_writes=True, steps=[
            dict(source_step=1, action="click", selector="查询", analysis="p17-private"),
            dict(source_step=1, action="expect_text", value="可配送")])])
        detail = ui.flow.run_once("awaiting_signoff")
        self.assertEqual(len(requests), 1)
        self.assertFalse(detail["allow_writes"])
        self.assertIn(("$.steps[0].analysis", "filtered"), self.notices(ui.flow, detail))

    def isolate_second_rule(self, stage):
        plan = self.setup_flow(batches.ParallelDesign)
        plan.scope(3)
        f = plan.flow

        def hook(phase, user, result):
            plan.reply(phase, user, result)
            if phase == stage and any(c["source"] == plan.rules[1] for c in user.get("points", user.get("cases"))):
                result["execute_now"] = True
        f.hook = hook
        f.start(allow_writes=True)
        detail = f.run_once("blocked")
        d = detail["delegation"]
        self.assertEqual(d["questions"], [])
        self.assertEqual(d["stage"], "execution", d["issue"])
        self.assertEqual([c["basis"] for c in detail["cases"]], [plan.rules[0], plan.rules[2]])
        self.assertEqual(d["scenarios"][1]["code"], stage + "_format")
        self.assertFalse(detail["runs"][0]["report"]["eligible"])
        self.assertEqual(f.visit.call_count, 2)
        self.assertIn(("$.execute_now", "isolated"), self.notices(f, detail))
        calls = plan.generated if stage == "generation" else plan.reviewed
        self.assertEqual(calls, [[1, 2, 3], [1, 2, 3], [1], [2], [2], [3]])

    def test_persistent_generation_error_keeps_other_points(self):
        self.isolate_second_rule("generation")

    def test_persistent_review_error_keeps_other_verified_points(self):
        self.isolate_second_rule("review")

    def test_one_rejected_case_covering_two_rules_never_sends_an_empty_review(self):
        f = self.setup_flow()
        rules = [fixture.SOURCE, "available = true。"]
        with f.ws.transaction(write=True) as db:
            db.execute("UPDATE designs SET requirement=? WHERE id='req'", ("\n".join(rules),))

        def hook(phase, user, result):
            if phase == "analysis":
                result.update(criteria=rules)
            if phase == "review":
                result["execute_now"] = True
        f.hook = hook
        f.start()
        d = f.run_once("blocked")["delegation"]
        self.assertNotIn("复核范围不能为空", d["issue"])
        self.assertIn(("$.execute_now", "isolated"), {(x["path"], x["action"]) for x in d["field_diagnostics"]})
        f.visit.assert_not_called()

    def test_failed_first_review_cannot_erase_last_reviewers_business_conflict(self):
        plan = self.setup_flow(batches.ParallelDesign)
        plan.scope(3)
        issue = "AC-003 有相互矛盾的业务规则，需要澄清。"

        def review(user, result):
            ids = plan.reviewed[-1]
            if 1 in ids:
                result["execute_now"] = True
            elif ids == [3]:
                result["issues"] = [issue]
        plan.on_review = review
        f = plan.flow
        f.start(allow_writes=True)
        detail = f.run_once("blocked")
        self.assertEqual(detail["delegation"]["questions"], [issue])
        self.assertEqual(len(f.decision_calls), 1)
        self.assertEqual(plan.reviewed.count([3]), 1)
        f.visit.assert_not_called()

    def test_split_does_not_erase_review_repairs_on_different_rows(self):
        plan = self.setup_flow(batches.ParallelDesign)
        plan.scope(3)

        def review(user, result):
            ids = plan.reviewed[-1]
            if 1 in ids:
                result["execute_now"] = True
            elif ids == [3]:
                result["repairs"] = [dict(row=1, reason="请求路径不一致")]
        plan.on_review = review
        plan.flow.start(allow_writes=True)
        detail = plan.flow.run_once("blocked")
        self.assertEqual([c["basis"] for c in detail["cases"]], [plan.rules[1]])
        self.assertFalse(detail["runs"][0]["report"]["eligible"])

    def test_rejected_objection_cannot_be_reclassified_as_isolated_format_error(self):
        for objection in (dict(summary=None, issues=["AC-003 存在冲突。"]),
                          dict(repairs=[dict(row=9, reason="目标地址错误")])):
            with self.subTest(objection=objection):
                plan = self.setup_flow(batches.ParallelDesign)
                plan.scope(3)

                def review(user, result):
                    if len(plan.reviewed) == 1:
                        result.update(objection)
                    elif len(user["cases"]) > 1:
                        result["execute_now"] = True
                plan.on_review = review
                plan.flow.start(allow_writes=True)
                detail = plan.flow.run_once("blocked")
                self.assertEqual(detail["delegation"]["stage"], "review")
                self.assertEqual(len(plan.reviewed), 2)
                plan.flow.visit.assert_not_called()
