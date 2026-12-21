"""Compile business goals into evidence-bound, read-only UI plans without a live model."""
from __future__ import annotations

import unittest
from unittest.mock import patch

from apps.api.app.personal import cycle_goal, cycle_planning, cycle_ui, delegate_checks, delegate_model
from apps.api.personal_tests import test_delegate_model as models


def case(action, expected):
    return dict(title="业务核对", precondition="", steps=[dict(action=action, expected=expected)])


def compile_case(source, action, expected, *, explore=True, requirement=None, writes=False):
    original = requirement or source
    cycle = dict(explore=explore, entry_path="/app#/start", model_planning=False, allow_writes=writes,
                 delegation=dict(requirement=original, answers=[]))
    row = dict(point="业务核对", source=source, content=case(action, expected))
    delegate_checks.check_source(cycle, row)
    plan = delegate_checks.compile_case(None, cycle, row, lambda _: None)
    if plan["auto_ui"]:
        cycle_ui.check_coverage(plan["steps"], row["content"], cycle["entry_path"])
    return plan


class BusinessGoals(unittest.TestCase):
    def test_confirmed_business_case_runs_again_from_case_library(self):
        cycle = dict(explore=True, entry_path="/", model_planning=False)
        approved = dict(steps=[], content=case("查询订单 A1001 的状态", "应显示“已发货”"))
        steps, mode, error = cycle_planning.prepare(None, cycle, approved, None)
        self.assertEqual((mode, error), ("goal", ""))
        self.assertEqual([s["action"] for s in steps], ["open", "fill", "click", "expect_text"])
        self.assertEqual([s["value"] for s in steps], ["", "A1001", "", "已发货"])
        self.assertFalse(cycle_planning.prepare(None, dict(cycle, explore=False), approved, None)[0])

    def test_queries_derive_controls_without_guessing_a_menu_or_route(self):
        for action, expected, label, value, verb in [
            ("查询上海的配送范围", "页面显示“可配送”", "城市", "上海", "查询"),
            ("查询订单 A1001 的状态", "应显示“已发货”", "订单号", "A1001", "查询"),
            ("查看订单 A1001 的状态", "应显示“已发货”", "订单号", "A1001", "查询"),
            ("在订单管理中按订单号 A1001 查询", "预期显示“已发货”", "订单号", "A1001", "查询"),
            ("通过订单编号 A1001 查询订单状态", "应显示“已发货”", "订单号", "A1001", "查询"),
            ("查询用户编号 A1001", "应显示“有效”", "用户编号", "A1001", "查询"),
            ("在项目管理中，按照项目名称“星河”检索", "页面显示“已立项”", "项目名称", "星河", "检索"),
            ("按商品名称为“茶具”查询", "页面显示“有货”", "商品名称", "茶具", "查询"),
            ("搜索“笔记本电脑”", "页面显示“新品”", "关键词", "笔记本电脑", "搜索"),
            ("按城市“西安”查询配送范围", "页面显示“暂停配送”", "城市", "西安", "查询"),
        ]:
            with self.subTest(action=action):
                plan = compile_case(action + "，" + expected + "。", action, expected)
                self.assertEqual(plan["plan_source"], "goal")
                steps = plan["steps"]
                self.assertEqual([s["action"] for s in steps], ["open", "fill", "click", "expect_text"])
                self.assertEqual(steps[0]["path"], "/app#/start")
                self.assertEqual((steps[1]["selector"], steps[1]["value"]), (label, value))
                self.assertEqual(steps[2]["selector"], verb)
                self.assertEqual(steps[3]["value"], expected.split("“")[1][:-1])
                self.assertEqual([s["source_step"] for s in steps], [0, 1, 1, 1])

    def test_combined_filters_preserve_order_data_and_quoted_joiners(self):
        expected = "页面显示“已发货”"
        for action, city in [("按订单号 A1001 和城市 上海查询", "上海"),
                             ("查询订单号 A1001、城市 上海", "上海"),
                             ("在订单管理中，查询订单号 A1001、城市 ‘呼和浩特’", "呼和浩特"),
                             ("查询订单号 A1001、城市 “甲和乙、丙或丁”", "甲和乙、丙或丁")]:
            with self.subTest(action=action):
                plan = compile_case(action + "，" + expected + "。", action, expected)
                actions = [(s["action"], s["selector"], s["value"]) for s in plan["steps"][1:-1]]
                self.assertEqual(actions, [("fill", "订单号", "A1001"), ("fill", "城市", city), ("click", "查询", "")])
        source = "查询订单号 A1001、城市 上海，" + expected
        for action in ("查询订单号 A1001", "查询城市 上海、订单号 A1001", "查询订单号 A1001、城市 北京",
                       "查询订单号 A1001、城市 上海、客户 张三"):
            with self.subTest(action=action), self.assertRaises(delegate_checks.NeedsInput):
                compile_case(source, action, expected)
        for action in ("查询订单号 A1001 或城市 上海", "查询订单号 A1001、订单编号 A1002", "查询订单号“A1”、“A2”",
                       "查询订单号 A1001、城市 TBD", "查询订单号 A1001、城市"):
            with self.subTest(action=action), self.assertRaises(delegate_checks.NeedsInput):
                compile_case(action + "，" + expected, action, expected)

    def test_semantically_equivalent_history_and_multiple_outcomes(self):
        expected = "页面显示“可配送”，且不显示“超出范围”"
        source = "查询上海的配送范围，" + expected + "。"
        result = compile_case(source, "在城市输入框输入“上海”，点击“查询”按钮", expected)
        self.assertEqual([item["action"] for item in result["steps"][-2:]], ["expect_text", "expect_hidden"])
        self.assertEqual(result["steps"][-1]["selector"], "超出范围")
        with self.assertRaises(delegate_checks.NeedsInput):
            compile_case(source, "查询上海的配送范围", "页面显示“可配送”")

    def test_view_named_object_does_not_guess_business_data(self):
        plan = compile_case("查看订单列表，页面显示“暂无订单”。", "查看订单列表", "页面显示“暂无订单”")
        self.assertEqual([item["action"] for item in plan["steps"]], ["open", "click", "expect_text"])
        self.assertEqual(plan["steps"][1]["selector"], "订单列表")
        source = "查询订单 A1001 后应显示“已受理”。"
        self.assertEqual(compile_case(source, "查询订单 A1001", "应显示“已受理”")["plan_source"], "goal")
        route = compile_case("查看订单列表，路径为 #/orders。", "查看订单列表", "路径为 #/orders")
        self.assertEqual(route["steps"][-1]["path"], "/app#/orders")

    def test_instruction_boundaries_and_missing_condition(self):
        action, expected = "查询上海的配送范围", "页面显示“可配送”"
        source = action + "，" + expected + "。"
        brief = "1. 业务需求：用户需要" + source
        for excerpt in (brief, source):
            with self.subTest(excerpt=excerpt):
                plan = compile_case(excerpt, action, expected, requirement=brief)
                self.assertEqual(plan["plan_source"], "goal")
        for action in ("查询订单的配送范围", "查询某城市的配送范围", "按城市“待提供”查询", "查询订单号 TBD"):
            with self.subTest(action=action), self.assertRaises(delegate_checks.NeedsInput):
                compile_case(action + "，" + expected, action, expected)

    def test_generated_actions_cannot_add_path_write_or_replace_data(self):
        source = "查询上海的配送范围，页面显示“可配送”。"
        for action in ("查询北京的配送范围", "在地址输入框输入“上海”，点击“查询”按钮",
                       "在城市输入框输入“上海市”，点击“查询”按钮", "在城市输入框输入“上海”，点击提交",
                       "打开 /orders，查询上海的配送范围", "打开首页", "点击查询", "在后台管理中查询上海的配送范围",
                       "查询上海的配送范围，点击保存", "点击删除", "在城市输入框输入“可配送”，点击查询"):
            for writes in (False, True):
                with self.subTest(action=action, writes=writes), self.assertRaises(delegate_checks.NeedsInput):
                    compile_case(source, action, "页面显示“可配送”", writes=writes)

    def test_clipped_prohibition_missing_input_and_altered_outcome(self):
        source = "查询上海的配送范围，页面显示“可配送”"
        for requirement in ("禁止" + source, "请勿" + source, "仅作反例：" + source,
                            source + "且不显示“失败”", source + "。不得查询上海的配送范围。"):
            with self.subTest(requirement=requirement), self.assertRaises(delegate_checks.NeedsInput):
                compile_case(source, "查询上海的配送范围", "页面显示“可配送”", requirement=requirement)
        with self.assertRaises(delegate_checks.NeedsInput):
            compile_case("查询订单状态，页面显示“可配送”。", "在订单号输入框输入“A1”，点击查询", "页面显示“可配送”")
        with self.assertRaises(delegate_checks.NeedsInput):
            compile_case("查询“上海”的配送范围。", "打开首页", "“上海”")
        with self.assertRaises(delegate_checks.NeedsInput):
            compile_case("查询订单 A1001 的状态，页面不显示“已发货”。", "查询订单 A1001 的状态", "“已发货”")
        with self.assertRaises(delegate_checks.NeedsInput):
            compile_case("查询上海的配送范围，页面显示“不可配送”。", "查询上海的配送范围", "可配送")

    def test_p5_behavior_and_explicit_controls_unchanged(self):
        source = "查询上海的配送范围，页面显示“可配送”。"
        with self.assertRaises(delegate_checks.NeedsInput):
            compile_case(source, "查询上海的配送范围", "页面显示“可配送”", explore=False)
        args = (models.RULE, models.CASE["steps"][0]["action"], models.CASE["steps"][0]["expected"])
        self.assertEqual(compile_case(*args), compile_case(*args, explore=False))
        with self.assertRaises(delegate_checks.NeedsInput):
            compile_case(models.RULE, "在城市输入框输入“北京”，点击“查询”按钮", "页面显示“可配送”")
        with patch.object(cycle_goal, "plan", side_effect=AssertionError("API became a UI goal")):
            result = compile_case("GET /orders 返回 HTTP 200。", "GET /orders", "HTTP 200")
            self.assertFalse(result["auto_ui"])

    def test_model_roles_ask_for_business_evidence_only_in_exploration_mode(self):
        fixture = models.DelegateModelTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        source = "查询上海的配送范围，页面显示“可配送”。"
        point = dict(title="配送范围", source=source)
        content = case("查询上海的配送范围", "页面显示“可配送”")
        calls = [
            (delegate_model.quality, [source], dict(models.QUALITY, criteria=[source])),
            (delegate_model.plan, [source, [], {}], dict(models.PLAN, points=[point])),
            (delegate_model.generate, [[point], {"requirement": source}],
             dict(items=[dict(number=1, cases=[content])])),
            (delegate_model.review, [source, [dict(point="配送范围", source=source, content=content)]],
             dict(summary="满足", issues=[])),
        ]
        for function, args, output in calls:
            with self.subTest(role=function.__name__):
                fixture.result = output
                function(*fixture.args, *args, explore=True)
                self.assertIn("在已授权页面寻找业务入口", fixture.system)
                self.assertIn("组合条件保持原顺序", fixture.system)
                function(*fixture.args, *args)
                self.assertNotIn("在已授权页面寻找业务入口", fixture.system)
