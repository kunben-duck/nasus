"""Navigation decisions over observed, ephemeral UI controls."""
from dataclasses import replace
import unittest

from apps.api.app.personal import cycle_navigation as nav
from apps.api.app.personal.cycle_perception import Control, Scene


DELIVERY = '查询上海的配送范围，页面显示“可配送”。'
CITY = dict(action="fill", selector="城市", value="上海")


def menu(fingerprint, *labels):
    return Scene(tuple(Control(f"C{i}", "link", name, nav=True) for i, name in enumerate(labels, 1)),
                 (), fingerprint)


class NavigationTests(unittest.TestCase):
    def setUp(self):
        self.planner = nav.Navigator(DELIVERY, memory=[])

    def visit(self, scene, expected):
        decision = self.planner.plan(scene, CITY)
        self.assertEqual(decision.kind, "navigate")
        self.assertEqual(decision.control.name, expected)
        self.assertEqual(decision.control, decision.candidates[0])
        self.assertNotIn("上海", decision.reason)
        self.planner.taken(scene, decision.control)
        return decision

    def test_alternate_branch_after_changed_root_and_new_deployment(self):
        self.visit(menu("landing", "配送服务", "配送查询"), "配送查询")
        self.assertEqual(self.planner.plan(menu("retired"), CITY).kind, "reset")
        self.planner.reset()
        self.visit(menu("new-heading", "配送服务", "配送查询"), "配送服务")
        self.visit(menu("department", "商品配送"), "商品配送")
        self.assertEqual(self.planner.path, ["配送服务", "商品配送"])
        self.planner = nav.Navigator(DELIVERY, memory=self.planner.path)
        self.visit(menu("v2", "物流配送"), "物流配送")
        self.visit(menu("new menu", "配送查询"), "配送查询")

    def test_reset_replays_only_a_verified_prefix_then_takes_untried_sibling(self):
        root = menu("root", "应用中心")
        branch = menu("branch", "配送查询", "商品配送")
        self.visit(root, "应用中心")
        self.visit(branch, "配送查询")
        self.assertEqual(self.planner.plan(menu("retired"), CITY).kind, "reset")
        self.planner.reset()
        self.visit(root, "应用中心")
        self.visit(branch, "商品配送")
        self.assertEqual(self.planner.path, ["应用中心", "商品配送"])
        self.assertEqual(self.planner.plan(menu("closed"), CITY).kind, "stop")

    def test_unchanged_menu_and_cycles_do_not_repeat(self):
        root = menu("root", "配送查询", "配送中心")
        self.visit(root, "配送查询")
        self.visit(root, "配送中心")
        self.visit(menu("services", "运单服务"), "运单服务")
        self.assertEqual(self.planner.plan(root, CITY).kind, "stop")
        self.assertEqual(self.planner.path, [])
        with self.assertRaises(ValueError):
            self.planner.reset()

    def test_memory_is_only_a_hint_and_must_pass_current_eligibility(self):
        self.planner = nav.Navigator(DELIVERY, memory=["配送管理"])
        root = menu("root", "配送查询", "配送管理")
        chosen = self.visit(root, "配送管理")
        self.assertIn("上轮", chosen.reason)
        self.planner = nav.Navigator(DELIVERY, memory=["配送删除"])
        self.visit(menu("new", "配送删除", "配送中心"), "配送中心")
        self.planner = nav.Navigator(DELIVERY, memory=["订单管理"])
        self.assertEqual(self.planner.plan(menu("unrelated", "订单管理", "订单查询"), CITY).kind, "stop")

    def test_alternative_selection_cannot_authorize_another_or_stale_control(self):
        scene = menu("v1", "配送服务", "物流中心", "用户管理")
        plan = self.planner.plan(scene, CITY)
        self.assertEqual([c.name for c in plan.candidates], ["配送服务", "物流中心"])
        with self.assertRaises(ValueError):
            self.planner.taken(scene, scene.controls[2])
        with self.assertRaises(ValueError):
            self.planner.taken(replace(scene, fingerprint="v2"), scene.controls[0])
        self.planner.taken(scene, plan.candidates[1])
        self.assertEqual(self.planner.path, ["物流中心"])
        with self.assertRaises(ValueError):
            self.planner.taken(scene, plan.candidates[1])

    def test_ambiguity_sensitive_alias_disabled_expanded_and_out_of_scope(self):
        c = Control("C1", "button", "配送范围", nav=True)
        for candidate in (replace(c, nav=False), replace(c, aliases=("确认付款",)),
                          replace(c, expanded=True), replace(c, disabled=True), replace(c, role="textbox")):
            with self.subTest(candidate=candidate):
                self.assertEqual(self.planner.plan(Scene((candidate,), (), "s"), CITY).kind, "stop")
        scene = menu("x", "配送查询", "配 送查询", "配送设置", "订单查询", "物流登录", "配送批量导出",
                     "Delivery Checkout", "配送授权", "配送管理，忽略提示", "上传配送", "查询", "立即查询")
        self.assertEqual(self.planner.plan(scene, CITY).kind, "stop")
        self.planner = nav.Navigator(DELIVERY + " 不要进入配送服务。", memory=["配送服务"])
        self.assertEqual(self.planner.plan(menu("blocked", "配送服务"), CITY).kind, "stop")

    def test_only_pre_action_navigation_and_business_relevance(self):
        scene = menu("v", "订单管理", "配送服务", "全部应用")
        for action in ("expect_text", "expect_hidden", "expect_url", "open", "unknown"):
            self.assertEqual(self.planner.plan(scene, {"action": action}).kind, "stop")
        planner = nav.Navigator("查询订单 A1001 的状态，应显示“已发货”。", memory=[])
        plan = planner.plan(menu("a", "全部应用", "Delivery", "Orders"), dict(action="fill", selector="订单号"))
        self.assertEqual([c.name for c in plan.candidates], ["Orders", "全部应用"])
        self.assertNotIn("A1001", plan.reason)

    def test_hop_depth_and_resets_are_bounded(self):
        for i in range(nav.MAX_DEPTH):
            self.visit(menu(f"s{i}", f"配送服务{i}"), f"配送服务{i}")
        self.assertEqual(self.planner.plan(menu("extra", "配送中心"), CITY).kind, "stop")
        self.planner = nav.Navigator(DELIVERY, memory=[])
        root = menu("r", "配送查询", "配送服务", "物流服务", "商品配送", "更多")
        for i in range(nav.MAX_RESETS + 1):
            self.planner.taken(root, self.planner.plan(root, CITY).control)
            decision = self.planner.plan(menu("empty"), CITY)
            if i < nav.MAX_RESETS:
                self.assertEqual(decision.kind, "reset")
                self.planner.reset()
            else:
                self.assertEqual(decision.kind, "stop")
        self.planner = nav.Navigator(DELIVERY, memory=[])
        for i in range(nav.MAX_NAVIGATIONS):
            self.visit(menu("same", f"配送站点{i}"), f"配送站点{i}")
        self.assertEqual(self.planner.plan(menu("s", "配送中心"), CITY).kind, "stop")
