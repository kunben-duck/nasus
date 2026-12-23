"""Explicit gateway length stops on the durable delegation path, without paid calls."""
import json
import unittest
from unittest.mock import patch

from apps.api.app.personal import chat_stream, cycle_events, cycle_store, provider, skill_registry
from apps.api.personal_tests import test_delegate_acceptance as acceptance, test_delegate_autonomy as batches


def truncated(used=None, **message):
    result = dict(choices=[dict(message={"role": "assistant", "content": '{"unfinished":"private-fragment',
                                         **message}, finish_reason="length")])
    if used is not None:
        result["usage"] = dict(completion_tokens=used)
    return result


class DelegatedLengthTests(unittest.TestCase):
    def setUp(self):
        self.t = t = batches.AutonomousDesignTests()
        self.addCleanup(t.doCleanups)
        t.setUp()
        self.f = t.flow
        self.requests = []
        self.fault = lambda phase, body: None
        self.enterContext(patch.object(provider, "post_chat", side_effect=self.reply))

    def reply(self, url, key, body, on_delta):
        inputs = json.loads(body["messages"][1]["content"])
        if "jobs" in inputs:
            phase = "schedule"
        else:
            response = self.f.reply(url, key, body, on_delta)
            phase = self.f.calls[-1]
        self.requests.append((phase, body["max_tokens"], inputs))
        fault = self.fault(phase, body)
        if fault:
            return fault
        self.assertNotEqual(phase, "schedule")
        return response

    def test_split_only_unfinished_generation_and_resume_at_same_cursor(self):
        t, f = self.t, self.f
        t.brief(8)
        t.selected = t.extracted = list(range(1, 9))

        def second_batch(phase, body):
            if phase == "generation" and len(t.batches) == 2:
                f.action("pause")
                return truncated(5600)

        self.fault = second_batch
        f.start()
        paused = f.run_once("paused")
        self.assertEqual(paused["delegation"]["generated"], 3)
        self.assertFalse(paused["cases"])
        f.visit.assert_not_called()
        f.action("resume")
        detail = f.run_once("awaiting_signoff")
        self.assertEqual(t.batches, [[1, 2, 3], [4, 5, 6], [4], [5], [6], [7, 8]])
        self.assertIn("截断", t.feedback[2])
        self.assertEqual([limit for phase, limit, _ in self.requests if phase == "generation"], [5600] * 6)
        self.assertEqual([len(r) for r in t.reviews], [8])
        self.assertEqual(detail["runs"][0]["report"]["passed"], 8)
        self.assertEqual(f.visit.call_count, 8)
        self.assertEqual(len({c["case_id"] for c in detail["cases"]}), 8)
        self.assertNotIn("private-fragment", str(detail))

    def test_known_limit_raises_only_one_request_and_never_repeats_the_prior_stages(self):
        self.fault = lambda phase, body: truncated(5600) if phase == "planning" and self.f.calls.count(phase) == 1 else None
        self.f.start()
        result = self.f.run_once("awaiting_signoff")
        self.assertEqual(self.f.calls, ["analysis", "planning", "planning", "generation", "review"])
        self.assertEqual([r[1] for r in self.requests], [4096, 5600, 8192, 5600, 4096])
        self.assertIn("紧凑", self.requests[2][2]["feedback"])
        self.assertIn("8192", str(result["delegation"]["repairs"]))
        self.assertEqual(result["runs"][0]["report"]["passed"], 2)

    def test_repeated_length_never_admits_or_uses_a_partial_review(self):
        f = self.f
        self.fault = lambda phase, body: truncated(1024, content='{"summary":"通过","issues":[]}') if phase == "review" else None
        f.start()
        stopped = f.run_once("blocked")
        self.assertEqual(self.f.calls, ["analysis", "planning", "generation", "review", "review"])
        self.assertEqual([r[1] for r in self.requests[-2:]], [4096, 4096])
        self.assertFalse(stopped["cases"])
        self.assertFalse(stopped["delegation"]["questions"])
        self.assertFalse(stopped["delegation"]["response_unknown"])
        self.assertIn("4096", stopped["delegation"]["issue"])
        self.assertIn("1024", stopped["delegation"]["issue"])
        self.assertIn("独立用例质量与覆盖复核", stopped["delegation"]["issue"])
        self.assertIn("finish_reason=length", stopped["delegation"]["issue"])
        f.visit.assert_not_called()
        self.fault = lambda phase, body: None
        f.action("retry")
        done = f.run_once("awaiting_signoff")
        self.assertEqual(done["runs"][0]["id"], stopped["runs"][0]["id"])
        self.assertEqual(self.f.calls.count("generation"), 1)
        self.assertEqual(f.visit.call_count, 2)

    def test_no_usage_retries_once_without_guessing_tokens_or_accepting_fallback(self):
        self.fault = lambda phase, body: truncated()
        self.f.start()
        detail = self.f.run_once("blocked")
        self.assertEqual([r[:2] for r in self.requests], [("analysis", 4096)] * 2)
        self.assertIn("截断", self.requests[1][2]["feedback"])
        self.assertFalse(detail["delegation"]["criteria"])
        self.assertNotIn("private-fragment", str(self.requests) + str(detail))
        with self.f.ws.transaction() as db:
            self.assertNotIn("private-fragment", str(cycle_events.events(db, self.f.id)))

    def test_even_an_explicit_length_cannot_retry_hidden_content_or_tool_calls(self):
        for extra in (dict(content="<think>private-fragment"), dict(tool_calls=[{"id": "x"}]),
                      dict(content='{"source":"temporary-key"}'), dict(role="tool")):
            with self.subTest(extra=extra):
                self.fault = lambda phase, body: truncated(4096, **extra)
                self.requests.clear()
                self.f.start()
                result = self.f.run_once("blocked")
                self.assertEqual(len(self.requests), 1)
                self.assertFalse(result["delegation"]["repairs"])
                self.assertNotIn("private-fragment", str(result))
                self.assertNotIn("temporary-key", str(result))

    def test_disabled_repair_never_spends_another_call(self):
        with self.f.ws.transaction(write=True) as db:
            version = skill_registry.snapshot(db, self.f.pid)["case-repair"]
            skill_registry.configure(db, self.f.pid, "case-repair", version=version, enabled=False)
        self.fault = lambda phase, body: truncated(4096)
        self.f.start()
        self.f.run_once("blocked")
        self.assertEqual(self.f.calls, ["analysis"])

    def test_streamed_refusal_and_legacy_tool_call_are_not_retryable(self):
        for delta in (dict(refusal="private-refusal"), dict(function_call=dict(arguments="private-arguments"))):
            with self.subTest(field=next(iter(delta))):
                frame = dict(choices=[dict(delta=delta, finish_reason="length")])
                reply = chat_stream.collect([("data: " + json.dumps(frame) + "\n\n").encode()])
                self.assertNotIn("private-", str(reply))
                self.fault = lambda phase, body: reply
                self.requests.clear()
                self.f.start()
                self.f.run_once("blocked")
                self.assertEqual(len(self.requests), 1)

    def test_gateway_rejecting_the_larger_limit_does_not_poison_manual_retry(self):
        def constrained(phase, body):
            if phase == "review":
                if body["max_tokens"] == 8192:
                    raise provider.ModelError("HTTP 400")
                return truncated(4096)

        self.fault = constrained
        self.f.start()
        stopped = self.f.run_once("blocked")
        self.assertIn("HTTP 400", stopped["delegation"]["issue"])
        self.f.visit.assert_not_called()
        self.fault = lambda phase, body: None
        self.f.action("retry")
        self.f.run_once("awaiting_signoff")
        self.assertEqual([limit for phase, limit, _ in self.requests if phase == "review"], [4096, 8192, 4096])
        self.assertIn("紧凑", self.requests[-1][2]["feedback"])

    def test_targeted_repair_keeps_all_reviewer_notes_and_rechecks_full_scope(self):
        def request_changes(phase, user, data):
            if phase == "review" and len(self.t.reviews) == 1:
                data["repairs"] = [dict(row=1, reason="核对首条路径"), dict(row=2, reason="核对次条断言")]

        self.t.update = request_changes
        self.fault = lambda phase, body: truncated(5600) if phase == "generation" and len(self.t.batches) == 2 else None
        self.f.start()
        detail = self.f.run_once("awaiting_signoff")
        self.assertEqual(self.t.batches, [[1, 2]] * 3)
        self.assertIn("核对首条路径", self.t.feedback[-1])
        self.assertIn("核对次条断言", self.t.feedback[-1])
        self.assertEqual([len(r) for r in self.t.reviews], [2, 2])
        self.assertEqual(detail["runs"][0]["report"]["passed"], 2)

    def test_optional_ranking_falls_back_to_the_host(self):
        self.fault = lambda phase, body: truncated() if phase == "schedule" else None
        self.f.start(model_planning=True)
        result = self.f.run_once("awaiting_signoff")
        self.assertEqual(self.requests[-1][0], "schedule")
        self.assertEqual(result["runs"][0]["plan"]["source"], "local")
        self.assertEqual(result["runs"][0]["report"]["passed"], 2)

    def test_explicit_retry_of_a_legacy_checkpoint_splits_before_sending(self):
        f = self.f
        self.fault = lambda phase, body: truncated() if phase == "generation" else None
        f.start()
        f.run_once("blocked")
        with f.ws.transaction(write=True) as db:
            cycle = cycle_store.get(db, f.pid, f.id)
            cycle["delegation"]["issue"] = "模型输出被截断，请检查模型和网关的输出限制。"
            for key in ("retried", "feedback", "single_left"):
                cycle["_work"].pop(key, None)
            cycle_store.save(db, cycle)
        self.fault = lambda phase, body: None
        self.t.batches.clear()
        f.action("retry")
        f.run_once("awaiting_signoff")
        self.assertEqual(self.t.batches, [[1], [2]])
        self.assertEqual(f.calls.count("analysis"), 1)
        self.assertEqual(f.calls.count("planning"), 1)


class SemanticLengthTests(unittest.TestCase):
    def test_only_failed_semantic_group_is_split_and_all_ids_are_preserved(self):
        t = acceptance.AcceptanceCycleTests()
        self.addCleanup(t.doCleanups)
        t.setUp()
        t.criteria *= 10

        def reply(url, key, body, on_delta):
            result = t.reply(url, key, body, on_delta)
            if len(t.semantic) == 2:
                return truncated()
            return result

        self.enterContext(patch.object(provider, "post_chat", side_effect=reply))
        detail = t.run_cycle()
        self.assertEqual([len(u["conditions"]) for u in t.semantic], [8, 2, 1, 1])
        self.assertEqual([u["conditions"][0]["id"] for u in t.semantic[2:]], ["AC-009", "AC-010"])
        self.assertEqual(t.f.calls.count("analysis"), 1)
        self.assertEqual(detail["runs"][0]["report"]["passed"], 1)
