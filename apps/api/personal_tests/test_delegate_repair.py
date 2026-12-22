"""Exercise the complete preparation loop against deterministic offline model replies."""
import json
import unittest
from unittest.mock import patch

from apps.api.app.personal import (cycle_events, cycle_service, cycle_store, delegate_model,
                                    delegate_repair, provider)
from apps.api.personal_tests import test_delegate_flow as fixture

CRITERION = dict(description="配送接口应返回 HTTP 200，available = true",
                 sourceEvidence=["GET /delivery", "HTTP 200，available = true"])


class RevisionTests(unittest.TestCase):
    def setUp(self):
        self.f = f = fixture.DelegationTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.seen = []
        self.verdict = "supported"
        self.check = lambda phase, user, data: None

        def record(phase, user, data):
            self.seen.append((phase, user))
            self.check(phase, user, data)

        f.hook = record

        def send(url, key, body, on_delta=None):
            if "验收语义一致性" not in body["messages"][0]["content"]:
                return f.reply(url, key, body, on_delta)
            self.assertEqual(body["model"], "analyst")
            self.assertNotIn("tools", body)
            f.calls.append("semantic")
            data = json.loads(body["messages"][1]["content"])
            self.assertTrue(data["acceptance"][0]["evidence"][0]["text"])
            result = {"checks": [dict(id=a["id"], verdict=self.verdict, reason="核对配送结果")
                                 for a in data["acceptance"]]}
            record("semantic", data, result)
            content = json.dumps(result, ensure_ascii=False)
            on_delta(content)
            return dict(choices=[dict(message=dict(role="assistant", content=content), finish_reason="stop")])

        self.enterContext(patch.object(provider, "post_chat", side_effect=send))

    def test_two_spans_to_one_case_and_repair_graph_are_persisted_before_execution(self):
        f = self.f

        def hook(phase, user, data):
            if phase == "analysis":
                data["criteria"] = [CRITERION]
            elif phase == "planning":
                data["points"][0]["source"] = "AC-001"
            elif phase == "generation" and f.calls.count(phase) == 1:
                data["items"][0]["cases"][0]["steps"][0]["expected"] = "HTTP 204"
            elif phase == "review" and f.calls.count(phase) == 1:
                data["issues"] = ["请核对布尔值断言"]
            self.assertEqual(f.visit.call_count, 0)

        self.check = hook
        f.start()
        d = f.run_once("awaiting_signoff")
        self.assertEqual(f.calls, ["analysis", "semantic", "planning", "generation", "generation", "review",
                                   "planning", "generation", "review"])
        self.assertEqual(self.seen[4][1]["context"]["repair"]["stage"], "generation")
        self.assertEqual(self.seen[6][1]["context"]["repair"]["reason"], "请核对布尔值断言")
        self.assertEqual(d["cases"][0]["criterion_ids"], ["AC-001"])
        self.assertIn("GET /delivery", d["cases"][0]["basis"])
        self.assertEqual(d["delegation"]["acceptance"][0]["verification"], "semantic")
        self.assertEqual(d["delegation"]["repair_calls"], 4)
        self.assertEqual(len(d["delegation"]["repairs"]), 2)
        self.assertIn("AC-001", d["runs"][-1]["report"]["markdown"])
        f.visit.assert_called_once()
        with f.ws.transaction() as db:
            log = cycle_events.events(db, f.id, limit=1000)
        starts = [e for e in log if e["kind"] == "activity.started"]
        stages = [json.loads(e["detail"]) for e in starts if e["role"] in ("analyst", "generator", "reviewer")]
        self.assertEqual([entry["stage"] for entry in stages], [
            "analysis", "analysis", "semantic", "planning", "generation", "generation", "generation",
            "review", "review", "review", "planning", "generation", "review", "review", "admission", "admission",
        ])
        self.assertTrue(all(not e["detail"] for e in starts if e["role"] in ("executor", "triage", "report", "gate")))
        fixes = [e for e in starts if "自主纠错" in e["label"]]
        dependencies = [json.loads(e["detail"])["requires"] for e in log if e["kind"] == "activity.dependencies"]
        self.assertEqual([json.loads(e["detail"]) for e in fixes], [
            {"stage": "generation", "target": "generation"}, {"stage": "review", "target": "planning"},
        ])
        for fix in fixes:
            self.assertTrue(any(fix["activity_id"] in refs for refs in dependencies))
        self.assertNotIn("temporary-key", str(log))

    def test_analysis_and_planning_fix_evidence_then_expand_without_rewriting_requirement(self):
        f = self.f

        def hook(phase, user, data):
            if phase == "analysis" and f.calls.count(phase) == 1:
                data["criteria"] = [dict(CRITERION, sourceEvidence=["页面显示配送状态"])]
            if phase == "planning" and f.calls.count(phase) == 1:
                data["points"][0]["source"] = "GET /delivery"

        self.check = hook
        f.start()
        result = f.run_once("awaiting_signoff")
        self.assertEqual([r["stage"] for r in result["delegation"]["repairs"]], ["analysis", "planning"])
        self.assertEqual(self.seen[1][1]["requirement"], fixture.SOURCE)
        self.assertIn("AC-001", self.seen[1][1]["repair"]["reason"])
        self.assertNotIn("页面显示配送状态", str(self.seen[1][1]))
        self.assertEqual(result["delegation"]["answers"], [])
        f.visit.assert_called_once()

    def test_unknown_semantic_response_is_never_reissued_and_explicit_retry_uses_same_checkpoint(self):
        f = self.f

        def hook(phase, user, data):
            if phase == "analysis":
                data["criteria"] = [CRITERION]
            if phase == "semantic" and f.calls.count(phase) == 1:
                raise provider.ModelError("connection lost", unknown=True)

        self.check = hook
        f.start()
        first = f.run_once("blocked")
        self.assertEqual(f.calls, ["analysis", "semantic"])
        self.assertTrue(first["delegation"]["unknown"])
        self.assertFalse(first["delegation"]["repairs"])
        f.visit.assert_not_called()
        f.action("retry")
        final = f.run_once("awaiting_signoff")
        self.assertFalse(final["delegation"]["unknown"])
        self.assertEqual(f.calls.count("analysis"), 1)
        self.assertEqual(f.calls.count("semantic"), 2)
        f.visit.assert_called_once()

    def test_missing_rule_is_reassessed_without_losing_previously_verified_scope(self):
        f = self.f
        extra = "GET /status 返回 HTTP 200，ready = true。"
        with f.ws.transaction(write=True) as db:
            db.execute("UPDATE designs SET requirement=? WHERE id='req'", (fixture.SOURCE + "\n" + extra,))

        def hook(phase, user, data):
            if phase == "analysis" and f.calls.count(phase) > 1:
                # The first revision tries to drop the original condition.
                data["criteria"] = [extra] if f.calls.count(phase) == 2 else [fixture.SOURCE, extra]
            if phase == "planning" and f.calls.count(phase) > 1:
                data["points"].append(dict(title="核对状态", source="AC-002"))
            if phase == "generation" and f.calls.count(phase) > 1:
                data["items"].append(dict(number=2, cases=[dict(title="服务状态", precondition="", steps=[
                    dict(action="GET /status", expected="HTTP 200，ready = true")])]))
            if phase == "review" and f.calls.count(phase) == 1:
                data.update(missingEvidence=[extra], issues=["漏掉状态检查"])

        self.check = hook
        f.start()
        d = f.run_once("awaiting_signoff")
        self.assertEqual(f.calls.count("analysis"), 3)
        self.assertEqual([r["target"] for r in d["delegation"]["repairs"]], ["analysis", "analysis"])
        self.assertEqual(d["delegation"]["criteria"], [fixture.SOURCE, extra])
        self.assertEqual(f.visit.call_count, 2)

    def test_no_release_if_a_rule_disappears_after_the_only_authorized_corrections(self):
        f = self.f
        self.check = lambda phase, user, data: data.update(criteria=[]) if phase == "analysis" else None
        f.start()
        d = f.run_once("blocked")
        self.assertEqual(f.calls.count("analysis"), 3)
        original = d["delegation"]["repairs"]
        f.action("clarify", note="按已有返回字段验证。")
        d = f.run_once("blocked")
        self.assertEqual(f.calls.count("analysis"), 4)
        self.assertEqual(d["delegation"]["repairs"], original)
        f.visit.assert_not_called()

    def test_semantic_objection_forces_new_evidence_and_does_not_invent_a_condition(self):
        f = self.f
        self.verdict = "unsupported"

        def hook(phase, user, data):
            if phase == "analysis" and f.calls.count(phase) == 1:
                data["criteria"] = [CRITERION]

        self.check = hook
        f.start()
        d = f.run_once("awaiting_signoff")
        self.assertEqual(f.calls[:3], ["analysis", "semantic", "analysis"])
        self.assertEqual(d["delegation"]["repairs"][0]["target"], "analysis")
        self.assertEqual(d["delegation"]["acceptance"][0]["verification"], "exact")
        self.assertEqual(f.calls.count("planning"), 1)

    def test_semantic_no_invented_or_missing_ids_and_bounded_retries(self):
        f = self.f

        def hook(phase, user, data):
            if phase == "analysis":
                data["criteria"] = [CRITERION]
            if phase == "semantic":
                data["checks"][0]["id"] = "AC-002"

        self.check = hook
        f.start()
        d = f.run_once("blocked")
        self.assertEqual(f.calls, ["analysis", "semantic", "semantic", "semantic"])
        self.assertEqual(len(d["delegation"]["repairs"]), 2)
        self.assertTrue(d["delegation"]["questions"])
        self.assertFalse(d["delegation"]["unknown"])
        self.assertFalse(d["cases"])
        f.visit.assert_not_called()

    def test_ambiguity_and_reviewer_question_request_user_facts_immediately(self):
        f = self.f

        def hook(phase, user, data):
            if phase == "analysis":
                data["criteria"] = [CRITERION]

        self.verdict = "clarify"
        self.check = hook
        f.start()
        d = f.run_once("blocked")["delegation"]
        self.assertTrue(d["questions"])
        self.assertFalse(d["repairs"])
        self.assertEqual(f.calls, ["analysis", "semantic"])
        self.check = lambda phase, user, data: data.update(questions=["还需要返回哪些字段？"]) if phase == "review" else None
        f.action("clarify", note="只需验证配送字段。")
        d = f.run_once("blocked")["delegation"]
        self.assertEqual(d["questions"], ["还需要返回哪些字段？"])
        self.assertFalse(d["repairs"])
        f.visit.assert_not_called()

    def test_pause_after_invalid_reply_does_not_duplicate_a_round_on_resume(self):
        f = self.f

        def hook(phase, user, data):
            if phase == "analysis" and f.calls.count(phase) == 1:
                f.action("pause")
                data.update(criteria=[])

        self.check = hook
        f.start()
        paused = f.run_once("paused")
        self.assertEqual(len(paused["delegation"]["repairs"]), 1)
        self.assertEqual(f.calls, ["analysis"])
        with f.ws.transaction(write=True) as db:
            cycle_service.recover(db)
        f.action("resume")
        d = f.run_once("awaiting_signoff")
        self.assertEqual(len(d["delegation"]["repairs"]), 1)
        self.assertEqual(f.calls.count("analysis"), 2)
        f.visit.assert_called_once()

    def test_no_auto_retry_on_gateway_or_credential_error(self):
        f = self.f
        self.enterContext(patch.object(delegate_model, "quality", side_effect=provider.ModelError("模型服务不可用")))
        f.start()
        d = f.run_once("blocked")["delegation"]
        self.assertEqual(d["issue"], "模型服务不可用")
        self.assertFalse(d["unknown"])
        self.assertFalse(d["repairs"])
        f.visit.assert_not_called()

    def test_replay_budget_stops_before_another_call_and_leaves_nothing_published(self):
        f = self.f
        self.enterContext(patch.object(delegate_repair, "MAX_REPEAT_CALLS", 1))
        self.check = lambda phase, user, data: data.update(issues=["核验失败"]) if phase == "review" else None
        f.start()
        d = f.run_once("blocked")
        self.assertEqual(f.calls, ["analysis", "planning", "generation", "review", "planning"])
        self.assertEqual(d["delegation"]["repair_calls"], 1)
        self.assertFalse(d["cases"])
        with f.ws.transaction() as db:
            self.assertFalse(list(cycle_store.candidates(db, f.pid)))
        f.visit.assert_not_called()
