"""Exercise concurrent planning and durable recovery through the actual cycle queue."""
from collections import Counter
import json
from threading import Barrier, Lock
from unittest import TestCase
from unittest.mock import patch

from apps.api.app.personal import cycle_events, cycle_service, delegate_planning, provider, skill_registry
from apps.api.personal_tests import test_delegate_flow as fixture
from apps.api.personal_tests.test_delegate_autonomy import group, source


class ParallelDesign(TestCase):
    def setUp(self):
        self.flow = f = fixture.DelegationTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.scope(17)
        f.hook = self.reply
        self.lock = Lock()
        self.planned, self.generated, self.reviewed = [], [], []
        self.on_plan = lambda ids, user, result, attempt: None
        self.on_review = lambda user, result: None

    def scope(self, n):
        self.rules = [source(i) for i in range(1, n + 1)]
        with self.flow.ws.transaction(write=True) as db:
            db.execute("UPDATE designs SET requirement=? WHERE id='req'", ("\n".join(self.rules),))

    def reply(self, phase, user, result):
        if phase == "analysis":
            result.update(criteria=self.rules)
        elif phase == "planning":
            context = user["context"]
            cards = context["reviewed_conditions"]
            ids = [int(c["id"][3:]) for c in cards]
            self.assertEqual(context["quality"]["criteria"], [source(i) for i in ids])
            self.assertEqual([c["index"] for c in cards], list(range(len(cards))))
            with self.lock:
                self.planned.append(ids)
                attempt = self.planned.count(ids)
            result.update(points=[dict(title=f"查询 {i}", source=card["id"]) for i, card in zip(ids, cards)])
            self.on_plan(ids, user, result, attempt)
        elif phase == "generation":
            ids = [self.rules.index(item["source"]) + 1 for item in user["points"]]
            self.generated.append(ids)
            result["items"] = [group(n, i) for i, n in enumerate(ids, 1)]
        else:
            self.reviewed.append([self.rules.index(c["source"]) + 1 for c in user["cases"]])
            self.on_review(user, result)

    def test_parallel_multiwave_full_report_with_local_type_repair_and_no_clipping(self):
        self.scope(53)
        barrier = Barrier(3, timeout=15)
        statuses = []

        def plan(ids, user, result, attempt):
            if ids[0] <= 17 and attempt == 1:
                statuses.append([p["status"] for p in self.flow.read()["delegation"]["planning_batches"]])
                barrier.wait()
            if ids[0] == 9:
                if attempt == 1:
                    result["points"] = None
                else:
                    self.assertIn("$.points", user["feedback"])
            else:
                self.assertNotIn("feedback", user)
            if ids[0] == 17:
                result["points"] = json.dumps(result["points"])
            if ids[0] == 25:
                result["points"][0]["title"] = "查询 1"

        self.on_plan = plan
        f = self.flow
        f.start()
        detail = f.run_once("awaiting_signoff")
        self.assertEqual(len(statuses), 3)
        self.assertTrue(all(row.count("running") == 3 for row in statuses))
        self.assertEqual(Counter(p[0] for p in self.planned), {1: 1, 9: 2, 17: 1, 25: 1, 33: 1, 41: 1, 49: 1})
        batches = detail["delegation"]["planning_batches"]
        self.assertTrue(all(b["status"] == "completed" for b in batches))
        self.assertEqual([b["attempts"] for b in batches], [1, 2, 1, 1, 1, 1, 1])
        self.assertEqual(sum(b["points"] for b in batches), 53)
        self.assertEqual([c["basis"] for c in detail["cases"]], self.rules)
        self.assertEqual(len(set(detail["delegation"]["points"])), 53)
        self.assertEqual(sum(self.reviewed, []), list(range(1, 54)))
        self.assertEqual(detail["runs"][-1]["report"]["passed"], 53)
        self.assertFalse(detail["signature"])
        with f.ws.transaction() as db:
            events = cycle_events.events(db, f.id, limit=5000)
        self.assertTrue(any("JSON 字符串" in e["text"] for e in events))
        for batch in batches:
            log = [e for e in events if e["activity_id"] == batch["activity_id"]]
            self.assertEqual(log[-1]["kind"], "activity.completed")
            self.assertTrue(any(e["kind"] == "progress" and "字符" in e["text"] for e in log))
        fix = next(e for e in events if e["label"] == "分批自动纠错")
        self.assertTrue(any(e["activity_id"] == batches[1]["activity_id"] and fix["activity_id"] in e["detail"]
                            for e in events))

    def test_pause_on_first_wave_preserves_completed_peers_and_feedback(self):
        self.scope(26)
        f = self.flow

        def plan(ids, user, result, attempt):
            if ids[0] == 9 and attempt == 1:
                f.action("pause")
                result["points"][0]["source"] = source(1)
            if attempt == 2:
                self.assertIn("本批", user["feedback"])

        self.on_plan = plan
        f.start()
        paused = f.run_once("paused")
        self.assertEqual([b["status"] for b in paused["delegation"]["planning_batches"]],
                         ["completed", "retrying", "completed", "pending"])
        self.assertFalse(paused["cases"])
        self.assertFalse(self.generated)
        f.service = cycle_service.CycleService(f.ws)
        f.action("resume")
        f.run_once("awaiting_signoff")
        self.assertEqual(Counter(p[0] for p in self.planned), {1: 1, 9: 2, 17: 1, 25: 1})

    def test_unexpected_worker_failure_never_replays_successful_siblings(self):
        f = self.flow

        def plan(ids, user, result, attempt):
            if ids[0] == 1 and attempt == 1:
                raise RuntimeError("private-failure-text")

        self.on_plan = plan
        f.start()
        stopped = f.run_once("blocked")
        self.assertTrue(stopped["delegation"]["response_unknown"])
        self.assertNotIn("private-failure-text", str(stopped))
        self.assertEqual([b["status"] for b in stopped["delegation"]["planning_batches"]],
                         ["blocked", "completed", "completed"])
        self.assertFalse(stopped["delegation"]["questions"])
        f.visit.assert_not_called()
        f.action("retry")
        f.run_once("awaiting_signoff")
        self.assertEqual(Counter(p[0] for p in self.planned), {1: 2, 9: 1, 17: 1})

    def test_repeated_bad_shape_rebuilds_only_that_slice_from_evidence(self):
        def plan(ids, user, result, attempt):
            if ids[0] == 9:
                result["points"] = None

        self.on_plan = plan
        f = self.flow
        f.start()
        done = f.run_once("awaiting_signoff")
        self.assertEqual(Counter(p[0] for p in self.planned), {1: 1, 9: 2, 17: 1})
        self.assertEqual(done["delegation"]["planning_batches"][1]["status"], "fallback")
        self.assertCountEqual([c["basis"] for c in done["cases"]], self.rules)
        self.assertEqual(sum(self.generated, []), [*range(1, 9), 17])
        self.assertFalse(done["delegation"]["questions"])

    def test_unresolved_objection_cannot_disappear_in_a_fallback(self):
        def plan(ids, user, result, attempt):
            if ids[0] == 9:
                result["points"] = None
                if attempt == 1:
                    result["questions"] = ["AC-009 的两种结果何时适用？"]

        self.on_plan = plan
        f = self.flow
        f.start()
        detail = f.run_once("blocked")
        self.assertFalse(detail["cases"])
        self.assertEqual(detail["delegation"]["planning_batches"][1]["status"], "blocked")
        self.assertFalse(self.generated)

    def test_truncation_splits_only_one_range_with_stable_ids(self):
        def plan(ids, user, result, attempt):
            if ids == list(range(9, 17)):
                raise provider.OutputTruncated(5600, 5600)

        self.on_plan = plan
        f = self.flow
        f.start()
        done = f.run_once("awaiting_signoff")
        batches = done["delegation"]["planning_batches"]
        self.assertEqual([len(b["criteria"]) for b in batches], [8, 4, 4, 1])
        self.assertEqual([c["basis"] for c in done["cases"]], self.rules)
        self.assertEqual(len(self.planned), 5)

    def test_batch_business_question_reaches_independent_clarification_only(self):
        def plan(ids, user, result, attempt):
            if ids[0] == 9:
                result["questions"] = ["AC-009 缺少业务状态，请明确适用范围。"]

        self.on_plan = plan
        f = self.flow
        f.start()
        d = f.run_once("blocked")["delegation"]
        self.assertEqual(len(f.decision_calls), 1)
        self.assertEqual(d["pending_decisions"][0]["criteria"], ["AC-009"])
        self.assertEqual(len(d["questions"]), 1)
        self.assertFalse(self.generated)
        f.visit.assert_not_called()

    def test_disabled_repair_never_resubmits_a_failed_job(self):
        f = self.flow
        with f.ws.transaction(write=True) as db:
            version = skill_registry.snapshot(db, f.pid)["case-repair"]
            skill_registry.configure(db, f.pid, "case-repair", version=version, enabled=False)
        self.on_plan = lambda ids, user, result, attempt: result.update(points=None) if ids[0] == 1 else None
        f.start()
        d = f.run_once("blocked")["delegation"]
        self.assertEqual(len(self.planned), 3)
        self.assertFalse(d["questions"])
        self.assertFalse(d["response_unknown"])
        self.assertIn("$.points", d["issue"])
        f.visit.assert_not_called()

    def test_late_review_retry_remaps_global_indices_and_splits_targeted_repairs(self):
        self.scope(20)

        def review(user, result):
            if len(self.reviewed) == 2:
                result["repairs"] = [dict(row=5, reason="批内越界")]
            if len(self.reviewed) == 3:
                self.assertIn("序号", user["feedback"])
                result["repairs"] = [dict(row=i, reason="复核本项原文") for i in range(1, 5)]

        self.on_review = review
        f = self.flow
        f.start()
        result = f.run_once("awaiting_signoff")
        self.assertEqual([len(r) for r in self.reviewed], [16, 4, 4, 16, 4])
        self.assertEqual(self.generated[-2:], [[17, 18, 19], [20]])
        self.assertEqual(len(result["cases"]), 20)
        self.assertEqual([c["basis"] for c in result["cases"]], self.rules)

    def test_pause_during_allocation_spends_no_calls_or_attempts(self):
        f = self.flow
        original = delegate_planning._snapshot

        def before_dispatch(service, cycle, *, launching=False):
            if launching:
                f.action("pause")
            return original(service, cycle, launching=launching)

        f.start()
        with patch.object(delegate_planning, "_snapshot", side_effect=before_dispatch):
            paused = f.run_once("paused")
        self.assertFalse(self.planned)
        self.assertTrue(all(b["attempts"] == 0 and b["status"] == "pending"
                            for b in paused["delegation"]["planning_batches"]))
        f.action("resume")
        f.run_once("awaiting_signoff")
        self.assertEqual(len(self.planned), 3)

    def test_small_plan_shape_failure_still_uses_grounded_fallback(self):
        self.scope(2)
        self.on_plan = lambda ids, user, result, attempt: result.update(points=None)
        f = self.flow
        f.start()
        result = f.run_once("awaiting_signoff")
        self.assertEqual(self.planned, [[1, 2], [1, 2]])
        self.assertEqual([c["basis"] for c in result["cases"]], self.rules)
        self.assertFalse(self.generated)
        self.assertFalse(result["delegation"]["questions"])
