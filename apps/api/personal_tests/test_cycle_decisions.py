"""Offline exercise of the real P7 control loop. No application or model is contacted."""
from dataclasses import replace
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from apps.api.app.personal import (
    cycle_explore, cycle_memory, cycle_navigation, cycle_perception as view,
    cycle_quality, cycle_ui_runner as runner, cycle_workflow,
)
from apps.api.app.personal.storage import Conflict


def tab(name):
    return view.Control("tab", "tab", name, nav=True, disclosure=True)


class LocalReplanning(unittest.TestCase):
    def test_only_inactive_business_panels_and_never_reopen_or_navigate_away(self):
        planner = cycle_navigation.Navigator("提交工单并查看工单结果", memory=["工单管理"], in_place=True)
        unrelated = (tab("订单中心"), tab("更多"), tab("工单审批"), tab("工单删除"),
                     replace(tab("工单管理"), role="link"), replace(tab("工单中心"), disclosure=False))
        step = dict(action="click", selector="审批通过")
        first = view.Scene(unrelated, (), "a")
        self.assertEqual(planner.plan(first, step).kind, "stop")
        panels = (tab("工单列表"), tab("工单详情"), tab("工单状态"))
        planner = cycle_navigation.Navigator("提交工单", in_place=True,
                    memory=cycle_memory.observation(["工单详情"], "button")[1])
        for index in range(2):
            scene = view.Scene((*unrelated, *panels), (), str(index))
            decision = planner.plan(scene, step)
            self.assertEqual(decision.kind, "navigate")
            if not index:
                self.assertEqual(decision.control.name, "工单详情")
            self.assertIn(decision.control, panels)
            planner.taken(scene, decision.control)
        self.assertEqual(planner.plan(first, step).kind, "stop")
        with self.assertRaises(ValueError):
            planner.reset()

    def test_panel_cannot_write_or_leave_even_with_write_consent(self):
        traffic = runner._Traffic("https://qa.test", True, lambda: False)
        url = httpx.URL("https://qa.test/path")
        traffic.in_place = traffic.finding_route = True
        traffic.validate(SimpleNamespace(method="GET", resource_type="fetch"), url)
        for method, kind in [("POST", "xhr"), ("GET", "document"), ("PATCH", "fetch")]:
            with self.assertRaises(runner._Unavailable):
                traffic.validate(SimpleNamespace(method=method, resource_type=kind), url)
        traffic.in_place = traffic.finding_route = False
        traffic.validate(SimpleNamespace(method="POST", resource_type="fetch"), url)


class Trace:
    memory = []

    def __init__(self):
        self.events = []
        self.controls = {}

    def check(self):
        pass

    def focus(self, step, index):
        self.step = index

    def hints(self, index):
        return []

    def previous_role(self, index):
        return ""

    def remember(self, index, route, role, *, scene, control):
        self.controls[index] = (route, role)

    def send(self, phase, text, **details):
        self.events.append(dict(step=self.step, phase=phase, text=text, **details))


class Decisions(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        content = dict(title="工单流程", precondition="", steps=[
            dict(action="创建工单，填写标题为“路灯维修”，点击提交", expected="页面显示“待审批”"),
            dict(action="点击审批通过", expected="页面显示“已通过”")])
        self.case = dict(case_id="A", point="工单", auto_ui=True, plan_source="workflow",
                         content=content, entry_path="/", steps=cycle_workflow.plan(content, "/", True))
        self.url = "https://qa.test"
        self.events = Trace()
        self.dispatched = []
        self.changed = False
        self.failed_at = None
        self.scope = runner._Traffic(self.url, True, lambda: False)
        self.scope.check_page = AsyncMock()
        self.page = SimpleNamespace(url=self.url, locator=lambda _: SimpleNamespace(evaluate=AsyncMock(return_value=False)))
        self.explorer = cycle_explore.Explorer(self.events, self.case)

    async def scene(self, page, origin, *, selector):
        if selector == "审批通过" and not self.changed:
            controls = (tab("工单详情"),)
        else:
            role = "select" if selector == "标题" else "button"
            controls = (view.Control("C1", role, selector, region="dialog" if selector == "标题" else ""),)
        return view.Scene(controls, (), selector)

    async def drive(self, page, origin, operation, target, scope, live, **kwargs):
        self.dispatched.append((operation.action, operation.selector))
        if operation.selector == "工单详情":
            self.assertTrue(scope.in_place and scope.finding_route)
            self.changed = True
        elif operation.action in ("click", "select"):
            self.assertFalse(scope.in_place or scope.finding_route)
        if self.events.step == self.failed_at:
            return ("failed", "断言不符") if operation.action.startswith("expect_") else ("unverified", "操作未知")
        return "passed", "通过"

    async def run_case(self):
        origin, steps = runner._validate_case(self.url, self.case, True)
        with (patch.object(view, "observe", self.scene),
              patch.object(view, "resolve", AsyncMock()),
              patch.object(runner, "_discover", AsyncMock()),
              patch.object(runner, "_capture", AsyncMock()),
              patch.object(runner, "_drive", self.drive)):
            result = await runner._run_steps(self.page, self.scope, origin, steps, lambda e: None,
                                             lambda meta, frame: None, self.explorer)
        return dict(steps=result, exploration=self.events.events)

    async def test_workflow_replans_without_mutating_approved_evidence(self):
        result = await self.run_case()
        self.assertEqual(self.dispatched, [("open", ""), ("click", "创建工单"), ("select", "标题"),
            ("click", "提交"), ("expect_text", ""), ("click", "工单详情"), ("click", "审批通过"), ("expect_text", "")])
        self.assertEqual(self.events.controls[6], (["工单详情"], "button"))
        self.assertEqual(self.case["steps"][2]["action"], "fill")
        self.assertEqual(result["steps"][2]["actual_action"], "select")
        self.assertTrue(cycle_quality._explored(self.case, result))
        self.assertNotIn("路灯维修", str(result["exploration"]))
        self.assertEqual([e["step"] for e in result["exploration"] if e["phase"] == "checkpoint"], [5, 7])
        self.assertTrue(any(e["phase"] == "replan" and e["step"] == 6 for e in result["exploration"]))
        result["exploration"].pop()
        self.assertFalse(cycle_quality._explored(self.case, result))

    async def test_intermediate_failure_stops_before_approval(self):
        self.failed_at = 5
        result = await self.run_case()
        self.assertEqual(result["steps"][-1]["status"], "failed")
        self.assertTrue(cycle_quality._explored(self.case, result))
        self.assertFalse(self.changed)
        self.assertNotIn(("click", "审批通过"), self.dispatched)

    async def test_uncertain_submit_never_retried(self):
        self.failed_at = 4
        result = await self.run_case()
        self.assertEqual(result["steps"][-1]["status"], "unverified")
        self.assertEqual(self.dispatched.count(("click", "提交")), 1)
        self.assertFalse(self.changed)
        with self.assertRaises(Conflict):
            runner._validate_case(self.url, self.case, False)

    async def test_closing_dialog_cannot_redirect_submit_to_background(self):
        _, steps = runner._validate_case(self.url, self.case, True)
        submit = steps[3]
        previous = view.Control("C1", "button", submit.selector, region="dialog")
        self.explorer.bound = previous
        self.events.focus(submit, 4)
        with (patch.object(view, "observe", self.scene),
              patch.object(view, "resolve", AsyncMock()),
              self.assertRaisesRegex(runner._Unavailable, "同名控件")):
            await self.explorer.bind(self.page, self.scope, self.url, submit, None)
        self.assertEqual(self.dispatched, [])

    async def test_value_assertions_keep_focused_region_and_do_not_navigate(self):
        _, steps = runner._validate_case(self.url, self.case, True)
        assertion = steps[2].model_copy(update={"action": "expect_value"})
        self.explorer.last_control = ("标题", "dialog")
        resolve = AsyncMock(return_value="field")
        with (patch.object(view, "observe", self.scene), patch.object(view, "resolve", resolve)):
            target = await self.explorer.locate(self.page, self.scope, self.url, assertion, 4, None, None)
            self.assertEqual(target, "field")
            self.assertEqual(resolve.await_args.args[2].region, "dialog")
            self.explorer.last_control = ("标题", "row")
            with self.assertRaisesRegex(runner._Unavailable, "同名控件"):
                await self.explorer.locate(self.page, self.scope, self.url, assertion, 4, None, None)
        self.assertFalse(self.events.events)
