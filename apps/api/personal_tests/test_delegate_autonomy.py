"""P6 regressions through the actual cycle dispatcher, with scripted model replies."""
import unittest

from apps.api.app.personal import cycle_events, delegate_scope, provider
from apps.api.personal_tests import test_delegate_flow as fixture


def source(n):
    return f"GET /area/{n} 返回 HTTP 200，enabled = true。"


def point(n):
    return dict(title=f"地区 {n}", source=source(n))


def group(n, number):
    return dict(number=number, cases=[dict(title=f"查询地区 {n}", precondition="", steps=[
        dict(action=f"GET /area/{n}", expected="HTTP 200，enabled = true")])])


class AutonomousDesignTests(unittest.TestCase):
    def setUp(self):
        self.flow = f = fixture.DelegationTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.selected = [1, 2]
        self.extracted = [1, 2]
        self.batches = []
        self.reviews = []
        self.feedback = []
        self.update = lambda phase, user, result: None
        f.hook = self.reply
        self.brief(2)

    def brief(self, count):
        with self.flow.ws.transaction(write=True) as db:
            db.execute("UPDATE designs SET requirement=? WHERE id='req'",
                       ("\n".join(source(i + 1) for i in range(count)),))

    def reply(self, phase, user, data):
        if phase == "analysis":
            data.update(criteria=[source(n) for n in self.extracted])
        elif phase == "planning":
            data.update(points=[point(n) for n in self.selected])
        elif phase == "generation":
            ids = [int(p["source"].split("/area/")[1].split()[0]) for p in user["points"]]
            self.batches.append(ids)
            self.feedback.append(user.get("feedback"))
            data["items"] = [group(n, i) for i, n in enumerate(ids, 1)]
        else:
            self.reviews.append(user["cases"])
        self.update(phase, user, data)

    def test_planner_missed_explicit_read(self):
        self.selected = [1]
        self.check_missing_point()

    def test_missing_get_reuses_matching_confirmed_case_without_duplicating_it(self):
        f = self.flow
        existing = dict(point="地区 2", source=source(2), content=group(2, 1)["cases"][0])
        with f.ws.transaction(write=True) as db:
            prior, = delegate_scope.publish(db, f.pid, "req", 1, source(1) + "\n" + source(2), [existing], "prior")
        self.selected = [1]
        f.start()
        d = f.run_once("awaiting_signoff")
        self.assertEqual(d["delegation"]["reused"], 1)
        self.assertEqual(d["delegation"]["generated"], 1)
        self.assertEqual(d["delegation"]["coverage"][1]["checks"], [dict(case_id=prior.case_id, step=1)])
        with f.ws.transaction() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM cases").fetchone()[0], 2)

    def test_analysis_and_reviewer_both_missed_a_failing_requirement(self):
        self.extracted = self.selected = [1]
        self.check_missing_point()

    def test_changed_get_assertion_never_reuses_old_result_or_mutates_history(self):
        f = self.flow
        old = source(2).replace("true", "false")
        content = group(2, 1)["cases"][0]
        content["steps"][0]["expected"] = "HTTP 200，enabled = false"
        existing = dict(point="地区 2", source=old, content=content)
        with f.ws.transaction(write=True) as db:
            db.execute("INSERT INTO designs(id,project_id,status,requirement) VALUES('old',?,'draft',?)",
                       (f.pid, old))
            prior, = delegate_scope.publish(db, f.pid, "old", 1, old, [existing], "prior")
        self.selected = [1]
        f.start()
        d = f.run_once("awaiting_signoff")
        self.assertEqual(d["delegation"]["reused"], 0)
        row, = [r for r in d["cases"] if r.get("based_on")]
        self.assertEqual(row["based_on"], dict(case_id=prior.case_id, revision=1))
        self.assertIs(row["steps"][0]["expected"], True)
        with f.ws.transaction() as db:
            original, = db.execute("SELECT content FROM revisions WHERE case_id=?", (prior.case_id,))
            self.assertIn("enabled = false", original[0])

    def test_model_cannot_promote_an_excluded_example_to_a_missing_read(self):
        f = self.flow
        with f.ws.transaction(write=True) as db:
            db.execute("UPDATE designs SET requirement=? WHERE id='req'",
                       (source(1) + "\n## 示例\n" + source(2),))
        self.selected = [1]
        f.start()
        d = f.run_once("blocked")
        self.assertIn("示例", d["delegation"]["issue"])
        self.assertEqual(f.calls, ["analysis", "analysis"])
        f.visit.assert_not_called()
        self.extracted, self.selected = [1], [1, 2]
        f.start()
        f.run_once("blocked")
        self.assertEqual(f.calls[-2:], ["planning", "planning"])
        f.visit.assert_not_called()

    def check_missing_point(self):
        f = self.flow
        f.visit.side_effect = lambda origin, step, fetch: (("failed", "字段错误") if step.path.endswith("/2")
                                                         else ("passed", "正确"))
        f.start(auto_bug=True)
        detail = f.run_once("waiting_fix")
        report = detail["runs"][0]["report"]
        self.assertEqual((report["total"], report["failed"], report["eligible"]), (2, 1, False))
        self.assertEqual(len(self.reviews[0]), 2)
        self.assertEqual(len(detail["delegation"]["coverage"]), 2)
        self.assertTrue(detail["delegation"]["repairs"])
        self.assertEqual({c["steps"][0]["path"] for c in detail["cases"]}, {"/area/1", "/area/2"})

    def test_bad_number_retries_only_the_failing_batch_with_feedback(self):
        self.brief(5)
        self.extracted = self.selected = list(range(1, 6))
        def fault(phase, user, data):
            if phase == "generation" and len(self.batches) == 2:
                data["items"][0]["number"] = 9
        self.update = fault
        self.flow.start()
        detail = self.flow.run_once("awaiting_signoff")
        self.assertEqual(self.batches, [[1, 2, 3], [4, 5], [4, 5]])
        self.assertIn("编号", self.feedback[-1])
        self.assertEqual(len(detail["cases"]), 5)
        self.assertEqual(detail["delegation"]["generated"], 5)
        with self.flow.ws.transaction() as db:
            log = cycle_events.events(db, self.flow.id)
            self.assertTrue(any("纠错" in e["text"] for e in log))

    def test_review_repair_regenerates_one_point_then_reviews_all(self):
        def fault(phase, user, data):
            if phase == "review" and len(self.reviews) == 1:
                data["repairs"] = [dict(row=2, reason="请具体说明地区的查询目标")]
            if phase == "generation" and len(self.batches) == 2:
                data["items"][0]["cases"][0]["title"] = "地区 2 的可用性"
        self.update = fault
        self.flow.start()
        detail = self.flow.run_once("awaiting_signoff")
        self.assertEqual(self.batches, [[1, 2], [2]])
        self.assertIn("查询目标", self.feedback[-1])
        self.assertEqual([len(rows) for rows in self.reviews], [2, 2])
        self.assertEqual(self.reviews[0][0], self.reviews[1][0])
        self.assertEqual(detail["cases"][1]["content"]["title"], "地区 2 的可用性")
        self.assertEqual(self.flow.visit.call_count, 2)

    def test_repeated_bad_reply_stops_without_publishing(self):
        def fault(phase, user, data):
            if phase == "generation":
                data["items"][0]["number"] = 9
        self.update = fault
        self.flow.start()
        detail = self.flow.run_once("blocked")
        self.assertEqual(self.batches, [[1, 2], [1, 2]])
        self.assertFalse(detail["cases"])
        self.assertIn("编号", detail["delegation"]["issue"])
        self.flow.visit.assert_not_called()

    def test_local_assertion_gap_does_not_regenerate_the_other_point(self):
        def fault(phase, user, data):
            if phase == "generation" and len(self.batches) == 1:
                data["items"][1]["cases"][0]["steps"][0]["expected"] = "HTTP 200"
        self.update = fault
        self.flow.start()
        d = self.flow.run_once("awaiting_signoff")
        self.assertEqual(self.batches, [[1, 2], [2]])
        self.assertIn("断言", self.feedback[-1])
        self.assertEqual([len(rows) for rows in self.reviews], [2])
        self.assertEqual([r["status"] for r in d["runs"][0]["report"]["coverage"]], ["passed"] * 2)

    def test_combined_review_only_asks_business_question_and_discards_rejected_draft(self):
        def fault(phase, user, data):
            if phase == "review" and len(self.reviews) == 1:
                data.update(issues=["是否只检查两个地区？"], repairs=[dict(row=2, reason="细化查询步骤")])
        self.update = fault
        f = self.flow
        f.start()
        d = f.run_once("blocked")
        self.assertEqual(d["delegation"]["questions"], ["是否只检查两个地区？"])
        f.visit.assert_not_called()
        f.action("clarify", note="本次只检查原需求中的两项。")
        f.run_once("awaiting_signoff")
        self.assertEqual(self.batches, [[1, 2], [2]])
        self.assertEqual([len(rows) for rows in self.reviews], [2, 2])

    def test_format_budget_is_shared_by_all_design_nodes(self):
        f = self.flow
        def fault(phase, user, data):
            if f.calls.count(phase) == 1:
                if phase == "analysis":
                    data["criteria"] = ["凭空出现的条件"]
                elif phase == "planning":
                    data["points"] = []
                elif phase == "generation":
                    data["items"][0]["number"] = 9
                else:
                    data["repairs"] = [dict(row=9, reason="用例序号错误")]
        self.update = fault
        f.start()
        d = f.run_once("blocked")
        self.assertEqual(f.calls, ["analysis"] * 2 + ["planning"] * 2 + ["generation"] * 2 + ["review"])
        self.assertEqual(len(d["delegation"]["repairs"]), 3)
        self.assertFalse(d["cases"])
        f.visit.assert_not_called()

    def test_repeated_review_never_accepts_rejected_case_or_blocks_independent_read(self):
        def fault(phase, user, data):
            if phase == "review":
                data["repairs"] = [dict(row=1, reason="缺失依据")]
        self.update = fault
        self.flow.start()
        d = self.flow.run_once("blocked")
        self.assertEqual(self.batches, [[1, 2], [1]])
        self.assertEqual([case["basis"] for case in d["cases"]], [source(2)])
        self.assertEqual(d["delegation"]["deferred_criteria"][0]["rule"], source(1))
        self.assertEqual(d["delegation"]["scenarios"][0]["code"], "case_quality")
        self.assertFalse(d["runs"][0]["report"]["eligible"])
        self.flow.visit.assert_called_once()
        self.assertEqual(self.flow.visit.call_args.args[1].path, "/area/2")

    def test_clarification_preserves_unchanged_drafts_only_and_reviews_new_scope(self):
        f = self.flow
        def question(phase, user, data):
            if phase == "review" and len(self.reviews) == 1:
                data.update(issues=["还有其他地区吗？"])
        self.update = question
        f.start()
        d = f.run_once("blocked")
        self.assertTrue(d["delegation"]["questions"])
        self.extracted = self.selected = [1, 2, 3]
        f.action("clarify", note=source(3))
        latest = f.run_once("awaiting_signoff")
        self.assertEqual(self.batches, [[1, 2], [3]])
        self.assertEqual([len(rows) for rows in self.reviews], [2, 3])
        self.assertEqual(len(latest["cases"]), 3)

    def test_pending_correction_survives_pause_without_repeating_first_attempt(self):
        f = self.flow
        def fault(phase, user, data):
            if phase == "generation" and len(self.batches) == 1:
                f.action("pause")
                data["items"][0]["number"] = 9
        self.update = fault
        f.start()
        f.run_once("paused")
        self.assertEqual(len(self.batches), 1)
        f.action("resume")
        f.run_once("awaiting_signoff")
        self.assertTrue(self.feedback[-1])
        self.assertEqual(len(self.batches), 2)

    def test_transport_failure_and_unknown_call_are_never_auto_resent(self):
        for unknown in (True, False):
            self.batches.clear()
            def fail(phase, user, result):
                if phase == "generation":
                    raise provider.ModelError("网络不可用", unknown=unknown)
            self.update = fail
            self.flow.start()
            self.flow.run_once("blocked")
            self.assertEqual(len(self.batches), 1)
            self.flow.visit.assert_not_called()
