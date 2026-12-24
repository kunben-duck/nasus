"""P11. Rebuild only validated read-only expectations and isolate retry budgets."""
import unittest

from apps.api.app.personal import agent_generation, delegate_repair, skill_registry
from apps.api.app.personal.design import Case
from apps.api.personal_tests import test_delegate_acceptance as acceptance, test_delegate_autonomy as batches


class AssertionTests(unittest.TestCase):
    def test_local_regeneration_may_repeat_the_whole_request_after_an_environment_note(self):
        rule = "GET /hours 返回 HTTP 200，open = true。"
        context = dict(requirement=rule, repair_sources=[rule], targeted=True, corrections=[],
                       repair_cards=[dict(id="AC-001", statement=rule, status="verified")])
        for condition in ("已授权访问入口", "系统已授权访问入口", "服务可用", "请先配置营业时间"):
            case = Case(title="核对营业时间", precondition=condition,
                        steps=[dict(action="GET /hours", expected=rule)])
            delegate_repair.restore_expectation(context, case, rule, "第 1 条用例")
            row = dict(point=case.title, source=rule, content=case.model_dump())
            self.assertEqual(delegate_repair.split_read_assertions([row], rule), 1)
            self.assertEqual(row["content"]["precondition"], condition if "配置" in condition else "")
            self.assertEqual(row["content"]["steps"][0]["expected"], "返回 HTTP 200，open = true")
            self.assertFalse(delegate_repair.local_issues(dict(criteria=[rule]), [row]))
        case = Case(title="核对营业时间", precondition="服务可用",
                    steps=[dict(action="GET /hours", expected="HTTP 200 且 open 为 true")])
        delegate_repair.restore_expectation(context | dict(requirement="服务可用\n" + rule), case, rule, "测试")
        self.assertEqual(case.precondition, "服务可用")

    def restore(self, source, action, expected, *, targeted=False, statement="", **overrides):
        card = dict(id="AC-001", statement=statement or source, status="verified")
        ctx = dict(requirement=source, repair_sources=[source], repair_cards=[card],
                   corrections=[], targeted=targeted) | overrides
        case = Case(title="验证", precondition="", steps=[dict(action=action, expected=expected)])
        delegate_repair.restore_expectation(ctx, case, source, "本批第 1 个测试点，第 1 条用例")
        self.assertEqual(bool(ctx["corrections"]), case.steps[0].expected != expected)
        self.assertEqual(case.steps[0].action, action)
        return case.steps[0].expected

    def test_ui_must_keep_the_whole_assertion_and_its_polarity(self):
        action = "点击“查询”按钮"
        original = "页面显示“可配送”"
        source = f"{action}，{original}。"
        self.assertEqual(self.restore(source, action, "页面应显示“可配送”"), original)
        for changed in ["页面不应显示“可配送”", "页面应显示“不可配送”", "页面应显示“可配送”且按钮禁用"]:
            with self.subTest(changed=changed):
                self.assertEqual(self.restore(source, action, changed), changed)
        negative = source.replace("显示", "不显示")
        self.assertEqual(self.restore(negative, action, original, statement=original), original)
        self.assertEqual(self.restore(source, "点击“提交”按钮", "AC-001"), "AC-001")
        self.assertEqual(self.restore(source + "按钮禁用。", action, "页面应显示“可配送”"), "页面应显示“可配送”")

    def test_request_path_json_types_status_and_authorization_cannot_change(self):
        original = "返回 HTTP 200，available = true"
        expected = "HTTP 200 且 available 为 true"
        rule, action = acceptance.RULE, "GET /delivery"
        self.assertEqual(self.restore(rule, action, "available = true，HTTP 200"), original)
        self.assertEqual(self.restore(rule, action, expected), original)
        for changed in ["AC-002", "HTTP 200 且 available 为 false", "HTTP 200 且 available 为 1",
                        "HTTP 200 且 available 为 null", 'HTTP 200 且 available 为 "true"',
                        "HTTP 200 且 enabled 为 true", "HTTP 201 且 available 为 true", "HTTP 201"]:
            with self.subTest(changed=changed):
                self.assertEqual(self.restore(rule, action, changed, targeted=True, statement=changed), changed)
        self.assertEqual(self.restore(rule, "GET /other", expected), expected)
        self.assertEqual(self.restore(rule, action, expected, requirement="禁止" + rule), expected)
        self.assertEqual(self.restore(rule, action, expected, repair_sources=[rule, rule]), expected)
        self.assertEqual(self.restore(rule.replace("GET", "POST"), "POST /delivery", expected), expected)
        self.assertEqual(self.restore(rule, action, "HTTP 200"), "HTTP 200")
        self.assertEqual(self.restore(rule, action, "HTTP 200", targeted=True), original)

    def test_retries_are_bounded_per_batch_and_never_resend_unknown_calls(self):
        work = dict(cursor=0)
        d = dict(p6=True, stage="generation")
        failure = agent_generation.InvalidResult("格式错误")
        unknown = agent_generation.InvalidResult("调用结果未知", unknown=True)
        for n in range(5):
            work.update(cursor=n * 3)
            self.assertFalse(delegate_repair.format_retry(d, work, unknown))
            self.assertEqual(delegate_repair.format_retry(d, work, failure), n < 4)
            self.assertFalse(delegate_repair.format_retry(d, work, failure))
        work.update(repair=[{"title": "重做"}])
        self.assertTrue(delegate_repair.format_retry(d, work, failure))
        self.assertFalse(delegate_repair.format_retry(d, work, failure))
        work.pop("repair")
        d["stage"] = "admission"
        for n in range(4):
            work.update(plans=[{}] * n)
            self.assertEqual(delegate_repair.format_retry(d, work, failure), n < 3)
            self.assertFalse(delegate_repair.format_retry(d, work, failure))


class GenerationFlowTests(unittest.TestCase):
    def setUp(self):
        self.t = t = batches.AutonomousDesignTests()
        self.addCleanup(t.doCleanups)
        t.setUp()
        self.f = t.flow

    def test_four_batches_with_paraphrases_need_no_regeneration(self):
        def fault(phase, user, data):
            if phase == "planning":
                # Each concurrent planner proposes points for its own reviewed conditions.
                assigned = user["context"]["quality"]["criteria"]
                data["points"] = [p for p in data["points"] if p["source"] in assigned]
            if phase == "generation":
                self.assertNotIn("repair_sources", user["context"])
                self.assertNotIn("repair_cards", user["context"])
                data["items"][-1]["cases"][0]["steps"][0]["expected"] = "HTTP 200 且 enabled 为 true"

        t = self.t
        t.extracted = t.selected = list(range(1, 11))
        t.brief(10)
        t.update = fault
        self.f.start()
        detail = self.f.run_once("awaiting_signoff")
        self.assertEqual(self.f.calls.count("planning"), 2)
        self.assertEqual(t.batches, [[1, 2, 3], [4, 5, 6], [7, 8, 9], [10]])
        self.assertEqual([len(rows) for rows in t.reviews], [10])
        self.assertEqual(self.f.visit.call_count, 10)
        self.assertIn("AC-010 的原文恢复完整预期", detail["runs"][0]["report"]["markdown"])

    def test_targeted_bad_number_retries_only_that_point_and_restores_missing_field(self):
        def fault(phase, user, data):
            if phase == "generation":
                if len(self.t.batches) == 2:
                    data["items"][0]["number"] = 2
                data["items"][-1]["cases"][0]["steps"][0]["expected"] = "HTTP 200"

        self.t.update = fault
        self.f.start()
        detail = self.f.run_once("awaiting_signoff")
        self.assertEqual(self.t.batches, [[1, 2], [2], [2]])
        self.assertIn("断言", self.t.feedback[-1])
        self.assertIn("编号", self.t.feedback[-1])
        self.assertEqual([len(rows) for rows in self.t.reviews], [2])
        self.assertTrue(all(row["steps"][0]["expected"] is True for row in detail["cases"]))
        self.assertEqual(self.f.visit.call_count, 2)

    def test_changed_field_value_gives_local_feedback_and_stops_before_admission(self):
        def fault(phase, user, data):
            if phase == "generation":
                data["items"][-1]["cases"][0]["steps"][0]["expected"] = "HTTP 200，enabled = false"

        self.t.update = fault
        self.f.start()
        detail = self.f.run_once("blocked")
        self.assertEqual(self.t.batches, [[1, 2], [1, 2]])
        self.assertIn("AC-002", self.t.feedback[-1])
        self.assertIn("第 2 个测试点，第 1 条用例，第 1 步", self.t.feedback[-1])
        self.assertNotIn("false", self.t.feedback[-1])
        self.assertFalse(detail["cases"])
        self.f.visit.assert_not_called()

    def test_matching_reviewed_reference_does_not_replace_the_evidence(self):
        def fault(phase, user, data):
            if phase == "generation":
                data["items"][1]["cases"][0]["steps"][0]["expected"] = "AC-002"

        self.t.update = fault
        self.f.start()
        detail = self.f.run_once("awaiting_signoff")
        self.assertEqual(self.t.batches, [[1, 2]])
        step, = self.t.reviews[0][1]["content"]["steps"]
        self.assertEqual(step, dict(action="GET /area/2", expected="返回 HTTP 200，enabled = true"))
        self.assertEqual(detail["cases"][1]["basis"], batches.source(2))

    def test_no_local_rewrite_for_write_authorization_or_disabled_repair(self):
        def fault(phase, user, data):
            if phase == "generation":
                data["items"][0]["cases"][0]["steps"][0]["expected"] = "HTTP 200 且 enabled 为 true"

        self.t.update = fault
        self.f.start(allow_writes=True)
        self.f.run_once("blocked")
        self.assertEqual(len(self.t.batches), 2)
        with self.f.ws.transaction(write=True) as db:
            skill_registry.configure(db, self.f.pid, "case-repair", version="1.0.0", enabled=False)
        self.f.start()
        self.f.run_once("blocked")
        self.assertEqual(len(self.t.batches), 3)
        self.f.visit.assert_not_called()
