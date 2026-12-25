"""Controller planning retains business intent while keeping raw case data local."""
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from apps.api.app.personal import (cycle_intent, cycle_ui, cycle_ui_agent as agent,
                                   cycle_ui_decision as decision, cycle_ui_goals as goals,
                                   cycle_ui_prompt as prompt, cycle_ui_runner as runner)
from apps.api.personal_tests import test_p26_decision as fixture


def choices_in(text):
    return {tuple(json.loads(row).values()) for row in text.splitlines() if row.startswith("{")}


class GoalPlanning(unittest.IsolatedAsyncioTestCase):
    async def test_approved_flow_reaches_controller_and_node_without_raw_values(self):
        model = fixture.ControllerDecision()
        self.addCleanup(model.doCleanups)
        model.setUp()
        output = []
        navigator = agent.Navigator(model.ws, "c", None, output.append)
        content = dict(steps=[dict(action="新建一个会话，发送“private-question”", expected="等待本次提问收到一条非空的助手回复")])
        entry = "/private-org/#/home"
        steps = cycle_ui.check_coverage(cycle_intent.plan(content, entry), content, entry)
        case = dict(_navigator=navigator, environment=dict(mode="fresh", instance="private-case"),
                    title="private-title", content=content)
        scope = SimpleNamespace(check=lambda: None, step=1, phase="prepare")
        view = dict(goal="verify_new", target="", state=dict(reset_pending=True), recent=["new"],
                    experience=[], choices=["recheck", "stop"], feedback="new_clicked_once", controls=[])
        model.http.return_value = fixture.reply(dict(action="recheck", id=""))

        async def request(*_):
            return await navigator._request(scope, view)

        with patch.object(runner, "_execute_steps", new=request):
            answer = await runner._run_steps(None, scope, None, steps, None, None, case=case)
        self.assertEqual(answer, dict(action="recheck", id=""))
        body = model.http.call_args.args[2]
        plan = json.loads(body["messages"][1]["content"])["state"]["plan"]
        self.assertIn("新建独立会话", plan["business"]["purpose"])
        self.assertEqual(plan["business"]["steps"], ["打开页面", "发送消息并等待回复", "核对本轮回复非空"])
        self.assertEqual(plan["business"]["checks"], [3])
        self.assertEqual(plan["business"]["completed"], 0)
        self.assertEqual(plan["business"]["phase"], "准备前置条件")
        self.assertIn("业务目标", output[0])
        self.assertNotIn("private-", str((body, output)))
        self.assertNotIn("plan", view["state"])
        self.assertIn("优先 recheck", body["messages"][0]["content"])

    def test_progress_includes_future_checks_without_reordering_or_expanding_permissions(self):
        def step(action, title=False):
            return SimpleNamespace(action=action, selector="会话标题" if title else "private-name",
                                   value="private-value", path="private-url")

        steps = [step("open"), step("capture", True), step("send"), step("expect_reply"), step("send"),
                 step("expect_reply"), step("expect_changed", True), step("expect_length", True)]
        business = goals.BusinessGoal.from_steps(steps, {"environment": {"mode": "continue"}})
        scope = SimpleNamespace(business_goal=business, step=5, phase="action")
        view = dict(goal="verify_identity", state={}, choices=["recheck", "stop", "enter"],
                    controls=[dict(id="s1", actions=["submit"], label="发送", zone="main", role="button")])
        updated, _ = goals.plan(view, [{"outcome": "selected"}], 32, scope=scope)
        payload, allowed = decision._request(updated)
        self.assertNotIn("private-", payload)
        self.assertEqual(allowed, {("recheck", ""), ("stop", "")})
        context = json.loads(payload)["state"]["plan"]["business"]
        self.assertIn("沿用前置会话、完成 2 轮问答", context["purpose"])
        self.assertEqual(context["checks"], [4, 6, 7, 8])
        self.assertEqual(context["completed"], 4)
        self.assertEqual(context["current"], 5)
        self.assertEqual(context["steps"][-1], "核对标题长度上限")
        scope.step = 7
        self.assertEqual(business.progress(scope)["phase"], "核验结果")

    def test_replan_lists_only_the_live_actions_and_uses_the_specific_feedback(self):
        view = dict(goal="new", feedback="page_changed", state={}, choices=["wait", "stop", "enter"],
                    controls=[dict(id="c2x1", actions=["new", "submit"], role="button",
                                   label="private-label", zone="main")])
        _, allowed = decision._request(view)
        reason = decision.InvalidDecision.hints["empty_object"]
        rules = prompt.rules(view, allowed, correction=reason, plain=True)
        self.assertEqual(choices_in(rules), {("wait", ""), ("stop", ""), ("new", "c2x1")})
        for expected in (reason, "重新规划", "JSON 正文", "UI 测试执行主控"):
            self.assertIn(expected, rules)
        for forbidden in ("confirm_fresh", "private-", "locate_title", "submit"):
            self.assertNotIn(forbidden, rules)
        self.assertLess(len(rules), 420)

    def test_read_only_alternatives_depend_on_remaining_checks(self):
        view = dict(goal="verify_new", state={"image_mode": "local"}, feedback="state_rechecked")
        actions = {("survey", ""), ("recheck", ""), ("stop", "")}
        rules = prompt.rules(view, actions)
        self.assertEqual(choices_in(rules), actions)
        self.assertIn("优先 survey", rules)
        self.assertNotIn("proceed", rules)
        self.assertNotIn("visual", rules)
        actions.remove(("survey", ""))
        self.assertNotIn("survey", prompt.rules(view, actions))

    def test_large_candidate_sets_do_not_repeat_page_data(self):
        view = dict(goal="option", state={}, feedback="observe_after_expand")
        rules = prompt.rules(view, {("option", f"c1x{i}") for i in range(24)})
        self.assertIn("controls", rules)
        self.assertNotIn("c1x", rules)
        self.assertIn("重新规划", rules)
