"""P7 through the cycle dispatcher, actual SQLite checkpoints and offline model transport."""
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

from apps.api.app.personal import cycle_events, cycle_quality, delegate_acceptance as ac, provider, skill_registry
from apps.api.personal_tests import test_delegate_flow as fixture

RULE = fixture.SOURCE


class AcceptanceCycleTests(unittest.TestCase):
    def setUp(self):
        self.f = f = fixture.DelegationTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.enterContext(patch.object(provider, "post_chat", side_effect=self.reply))
        self.semantic = []
        self.criteria = [dict(statement="配送接口响应成功，可配送。", evidence=[RULE])]
        self.decision = lambda item: dict(id=item["id"], reason="接口与返回值一致。", verdict="supported")
        self.extra = {}
        f.hook = self.hook

    def hook(self, phase, user, data):
        if phase == "analysis":
            data.update(criteria=self.criteria, **self.extra)
        if phase == "planning":
            data["points"][0]["source"] = user["context"]["reviewed_conditions"][0]["id"]
        if phase == "generation":
            case = data["items"][0]["cases"][0]
            case["priority"] = "P1"
            step = case["steps"][0]
            step["expected_result"] = step.pop("expected").replace("，", ",")

    def reply(self, url, key, body, on_delta=None):
        user = json.loads(body["messages"][1]["content"])
        if "conditions" not in user:
            return self.f.reply(url, key, body, on_delta)
        self.assertEqual(body["model"], "analyst")
        self.assertNotIn("tools", body)
        self.semantic.append(user)
        reviews = [self.decision(item) for item in user["conditions"]]
        text = json.dumps(dict(reviews=reviews, confidence=1), ensure_ascii=False)
        on_delta(text)
        return dict(choices=[dict(message=dict(role="assistant", content=text), finish_reason="stop")])

    def brief(self, text):
        with self.f.ws.transaction(write=True) as db:
            db.execute("UPDATE designs SET requirement=? WHERE id='req'", (text,))

    def events(self):
        with self.f.ws.transaction() as db:
            return cycle_events.events(db, self.f.id)

    def run_cycle(self, state="awaiting_signoff"):
        self.f.start()
        return self.f.run_once(state)

    def test_verbatim_spans_independent_review_filtering_and_frozen_report(self):
        self.criteria[0]["evidence"] = ["GET /delivery", "返回 HTTP 200，available = true。"]
        self.extra = {"score": 98, "suggestions": ["private-extra"]}
        detail = self.run_cycle()
        d = detail["delegation"]
        self.assertEqual(d["criteria"], [RULE])
        card, = d["acceptance"]
        self.assertEqual(card["statement"], self.criteria[0]["statement"])
        self.assertEqual(card["status"], "verified")
        self.assertEqual(len(card["evidence"]), 2)
        self.assertEqual(len(self.semantic), 1)
        self.assertTrue(ac.valid(d))
        for s in card["evidence"]:
            self.assertEqual(RULE[s["start"]:s["end"]], s["quote"])
        report = detail["runs"][-1]["report"]
        self.assertTrue(report["eligible"])
        self.assertIn(card["statement"], report["markdown"])
        self.assertIn("AC-001", report["markdown"])
        self.assertFalse(detail["signature"])
        events = self.events()
        self.assertTrue(any(e["role"] == "reviewer" and "语义复核" in e["label"] and
                            e["kind"] == "activity.dependencies" for e in events))
        self.assertTrue(any("冗余字段" in e["text"] for e in events))
        self.assertTrue(any("expected_result" in e["text"] for e in events))
        self.assertNotIn("private-extra", str(detail) + str(events))
        altered = deepcopy(d)
        altered["acceptance"][0]["statement"] = "配送接口返回 HTTP 500"
        self.assertFalse(ac.valid(altered))
        for field in ("start", "quote", "source"):
            changed = deepcopy(detail)
            changed["delegation"]["acceptance"][0]["evidence"][0][field] = 99 if field == "start" else "changed"
            report = cycle_quality.make_report(changed, changed["runs"][-1])
            self.assertFalse(report["eligible"])
            self.assertEqual(report["coverage"][0]["status"], "unverified")

    def test_malformed_assessment_recovers_verifiable_rules_with_visible_status(self):
        self.criteria = []
        d = self.run_cycle()["delegation"]
        self.assertEqual(self.f.calls.count("analysis"), 2)
        self.assertEqual(d["acceptance"][0]["status"], "fallback")
        self.assertTrue(ac.valid(d))
        self.assertTrue(any("按原文恢复" in n for n in d["repairs"]))

    def test_changed_literal_cannot_be_approved_even_by_the_reviewer(self):
        self.criteria[0]["statement"] = "GET /delivery 返回 HTTP 201，available = false。"
        detail = self.run_cycle()
        card, = detail["delegation"]["acceptance"]
        self.assertEqual((card["status"], card["statement"]), ("fallback", RULE))
        self.assertEqual(detail["cases"][0]["steps"][0]["status"], 200)

    def test_legacy_punctuation_resolves_without_an_extra_model_call(self):
        self.criteria = [RULE.replace("，", ",")]
        d = self.run_cycle()["delegation"]
        self.assertEqual(d["criteria"], [RULE])
        self.assertFalse(self.semantic)
        self.assertIn("排版", d["acceptance"][0]["reason"])

    def test_legacy_unlocatable_summary_gets_feedback_then_original_text(self):
        self.criteria = ["配送服务应正常响应"]
        self.decision = lambda item: dict(id=item["id"], verdict="rewrite", evidence=[RULE], reason="原文明确返回值")
        d = self.run_cycle()["delegation"]
        self.assertEqual(self.f.calls.count("analysis"), 2)
        self.assertEqual(d["acceptance"][0]["status"], "fallback")
        self.assertEqual(d["criteria"], [RULE])
        self.assertTrue(any("AC-001" in n and "证据未定位" in n for n in d["repairs"]))

    def override_plan(self, source, **fields):
        attempts = []

        def override(phase, user, data):
            self.hook(phase, user, data)
            if phase == "planning":
                attempts.append(user)
                data.update(points=[dict(title="建议的测试点", source=source)], **fields)
            if phase == "generation":
                self.assertEqual(user["points"][0]["source"], RULE)

        self.f.hook = override
        return attempts

    def test_planner_echoing_reviewed_statement_uses_the_original_without_retry(self):
        attempts = self.override_plan(self.criteria[0]["statement"])
        result = self.run_cycle()
        self.assertEqual(len(attempts), 1)
        self.assertEqual(result["cases"][0]["basis"], RULE)
        self.assertEqual(result["runs"][0]["report"]["passed"], 1)
        self.assertEqual(self.f.calls, ["analysis", "planning", "generation", "review"])

    def test_repeated_unbound_points_discard_the_plan_and_recheck_only_the_verified_get(self):
        invented = "点击不存在的菜单后显示一个新地址"
        attempts = self.override_plan(invented)
        result = self.run_cycle()
        self.assertEqual(len(attempts), 2)
        self.assertIn("第 1 条新增测试点", attempts[1]["feedback"])
        self.assertNotIn(invented, attempts[1]["feedback"])
        self.assertEqual(self.f.calls, ["analysis", "planning", "planning", "review"])
        self.assertEqual(self.f.visit.call_count, 1)
        case, = result["cases"]
        self.assertEqual(case["basis"], RULE)
        self.assertNotEqual(case["point"], "建议的测试点")
        self.assertEqual(case["steps"][0]["path"], "/delivery")
        report = result["runs"][0]["report"]
        self.assertNotIn(invented, report["markdown"])
        self.assertIn("按已复核的验收条件重新规划", report["markdown"])
        self.assertEqual(report["passed"], 1)

    def test_unbound_points_do_not_discard_questions_or_history_decisions(self):
        for fields in [dict(questions=["哪种配送方式？"]),
                       dict(reuse=[dict(case_id="unavailable", reason="历史相同", source=RULE)])]:
            with self.subTest(fields=fields):
                self.override_plan("无依据的新增点", **fields)
                detail = self.run_cycle("blocked")
                self.assertFalse(detail["cases"])
                self.assertEqual(detail["delegation"]["stage"], "planning")
                self.f.visit.assert_not_called()

    def test_no_plan_rebuild_when_repair_disabled_or_writes_enabled(self):
        attempts = self.override_plan("无依据的新增点")
        self.f.start(allow_writes=True)
        self.f.run_once("blocked")
        self.assertEqual(len(attempts), 2)
        with self.f.ws.transaction(write=True) as db:
            skill_registry.configure(db, self.f.pid, "case-repair", version="1.0.0", enabled=False)
        self.run_cycle("blocked")
        self.assertEqual(len(attempts), 3)
        self.f.visit.assert_not_called()

    def test_business_conflict_has_two_exact_sources_and_no_auto_continue(self):
        other = RULE.replace("true", "false")
        self.brief(RULE + "\n" + other)
        self.criteria = [dict(statement="同一请求的 available 预期相反", evidence=[RULE, other])]
        self.decision = lambda item: dict(id=item["id"], verdict="conflict", reason="available 应为 true 还是 false？")
        d = self.run_cycle("blocked")["delegation"]
        self.assertFalse(d.get("can_continue"))
        self.assertIn("AC-001", d["questions"][0])
        card = d["acceptance"][0]
        self.assertEqual(card["status"], "conflict")
        self.assertEqual([s["quote"] for s in card["evidence"]], [RULE, other])
        self.f.visit.assert_not_called()
        self.assertEqual(self.f.calls, ["analysis"])

    def test_conflict_in_a_single_sentence_cannot_turn_into_a_passing_fallback(self):
        source = "查询时必须显示配送信息，同时禁止显示配送信息。"
        self.brief(source)
        self.criteria = [dict(statement="配送信息是否可见", evidence=[source])]
        self.decision = lambda item: dict(id=item["id"], verdict="conflict", reason="要求同时显示和隐藏。")
        d = self.run_cycle("blocked")["delegation"]
        self.assertEqual(d["acceptance"][0]["status"], "conflict")
        self.assertFalse(ac.valid(d))
        self.f.visit.assert_not_called()

    def test_identical_results_use_the_occurrence_after_their_own_action(self):
        result = "页面显示“可配送”。"
        one, two = "点击“上海”按钮。", "点击“杭州”按钮。"
        brief = "\n".join([one, result, two, result])
        records, _ = ac.prepare(brief, [dict(statement=c, evidence=[c, result]) for c in (one, two)], [], retry=True)
        self.assertEqual(records[1]["evidence"][1]["start"], brief.rindex(result))
        for row in records:
            ac.decide(brief, [], row, dict(verdict="supported", evidence=[], reason="一致"))
        rules, cards = ac.finalize(brief, [], records, [])
        self.assertEqual(rules, [one + "\n" + result, two + "\n" + result])
        self.assertTrue(ac.valid(dict(p7=True, criteria=rules, acceptance=cards, requirement=brief, answers=[])))

    def test_semantic_review_batches_do_not_repeat_the_successful_batch(self):
        self.criteria *= 9
        def decide(item):
            bad = len(self.semantic) == 2
            return dict(id="AC-998" if bad else item["id"], verdict="supported", reason="依据一致")
        self.decision = decide
        d = self.run_cycle()["delegation"]
        self.assertEqual([len(p["conditions"]) for p in self.semantic], [8, 1, 1])
        self.assertEqual(len(d["acceptance"]), 1)
        self.assertEqual(self.f.calls.count("analysis"), 1)

    def test_missing_business_fact_requires_an_answer(self):
        self.brief("查询配送结果。")
        self.criteria = [dict(statement="核对配送结果", evidence=["查询配送结果。"])]
        self.decision = lambda item: dict(id=item["id"], verdict="missing", reason="查询哪个地区，预期结果是什么？")
        d = self.run_cycle("blocked")["delegation"]
        self.assertEqual(d["acceptance"][0]["status"], "missing")
        self.assertIn("哪个地区", d["questions"][0])
        self.f.visit.assert_not_called()

    def test_bad_review_retries_only_review_then_recovers_literal_basis(self):
        self.decision = lambda item: dict(id="AC-999", verdict="supported", reason="错号")
        d = self.run_cycle()["delegation"]
        self.assertEqual(self.f.calls.count("analysis"), 1)
        self.assertEqual(len(self.semantic), 2)
        self.assertIn("编号", self.semantic[-1]["feedback"])
        self.assertEqual(d["acceptance"][0]["status"], "fallback")
        self.assertEqual(self.f.visit.call_count, 1)

    def test_interrupted_review_resumes_at_its_own_checkpoint(self):
        decision = self.decision

        def interrupted(item):
            raise provider.ModelError("结果未知", unknown=True)

        self.decision = interrupted
        detail = self.run_cycle("blocked")
        self.assertTrue(detail["delegation"]["response_unknown"])
        self.assertEqual(len(self.semantic), 1)
        self.f.visit.assert_not_called()
        self.decision = decision
        self.f.action("retry")
        ready = self.f.run_once("awaiting_signoff")
        self.assertEqual(ready["runs"][0]["id"], detail["runs"][0]["id"])
        self.assertFalse(ready["delegation"]["response_unknown"])
        self.assertEqual(self.f.calls.count("analysis"), 1)
        self.assertEqual(len(self.semantic), 2)

    def test_authorization_extra_is_not_a_repairable_format_issue(self):
        self.extra = {"sign": True}
        detail = self.run_cycle("blocked")
        self.assertIn("授权", detail["delegation"]["issue"])
        self.assertFalse(detail["delegation"]["response_unknown"])
        self.assertFalse(self.semantic)
        self.assertEqual(self.f.calls, ["analysis"])
        self.f.visit.assert_not_called()
