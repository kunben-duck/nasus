"""Autonomous browser intent compilation, independent of Playwright and a model."""
from copy import deepcopy
import unittest

from apps.api.app.personal import cycle_intent as intent


def case(*rows, precondition=""):
    return dict(title="配送查询", precondition=precondition,
                steps=[dict(action=action, expected=expected) for action, expected in rows])


class IntentTests(unittest.TestCase):
    def test_entry_is_exact_including_app_subpath_query_and_hash_route(self):
        entry = "/demo/?build=test#/delivery/list"
        for precondition in ("无需登录", "未登录状态", "匿名用户", "no login required"):
            steps = intent.plan(case(("打开首页", "页面显示“配送查询”"), precondition=precondition), entry)
            self.assertEqual([s["action"] for s in steps], ["open", "expect_text"])
            self.assertEqual([s["source_step"] for s in steps], [0, 1])
            self.assertEqual(steps[0]["path"], entry)
            self.assertEqual(steps[1]["value"], "配送查询")
            self.assertTrue(all(s["auto"] and s["method"] == "UI" for s in steps))

    def test_same_origin_hash_navigation_and_expectations(self):
        content = case(("点击“查询”", "页面跳转到 #/results"),
                       ("打开 /app#/other", "路径为 /app#/other"))
        steps = intent.plan(content, "/app?mode=test#/main")
        self.assertEqual([s["path"] for s in steps[2:]], ["/app#/results", "/app#/other", "/app#/other"])
        with self.assertRaises(ValueError):
            intent.plan(case(("点击“查询”", "页面跳转到 #//other")), "/app")

    def test_every_action_and_assertion_maps_to_the_original_order(self):
        content = case(("在“城市”输入框中输入“上海”", "城市输入框显示“上海”"),
                       ("点击“查询”按钮", "页面显示“可配送”"))
        steps = intent.plan(content, "/")
        self.assertEqual([(s["action"], s["selector"], s["value"], s["source_step"]) for s in steps[1:]], [
            ("fill", "城市", "上海", 1), ("expect_value", "城市", "上海", 1),
            ("click", "查询", "", 2), ("expect_text", "", "可配送", 2)])
        self.assertEqual(intent.validate(content, "/", steps[1:]), steps)
        compound = intent.plan(case(("在城市输入框输入“上海”，点击“查询”按钮", "页面显示“可配送”")), "/")
        self.assertEqual([s["action"] for s in compound], ["open", "fill", "click", "expect_text"])
        self.assertEqual([s["source_step"] for s in compound], [0, 1, 1, 1])

    def test_control_states_and_multi_assertion(self):
        content = case(("在省份下拉框选择“广东”", "省份显示“广东”"),
                       ("勾选“同意条款”", "同意条款复选框已勾选，保存按钮可用"),
                       ("取消勾选“同意条款”", "同意条款未选中，保存按钮不可点击"),
                       ("点击“取消”", "页面不显示“条款说明”"))
        steps = intent.plan(content, "/")
        self.assertEqual([s["action"] for s in steps],
                         ["open", "select", "expect_value", "check", "expect_checked", "expect_enabled",
                          "uncheck", "expect_unchecked", "expect_disabled", "click", "expect_hidden"])
        self.assertEqual(steps[5]["selector"], "保存")
        self.assertEqual(steps[-1]["selector"], "条款说明")

    def test_named_navigation_clear_and_english_forms(self):
        content = case(("打开 /search", "路径为 /search"),
                       ('Fill the City field with "Paris, France" and click the "Search" button',
                        'The page displays "Delivery available"'),
                       ("清空城市输入框", "城市输入框显示“”"),
                       ('Select "Large" from "Size"', 'Size dropdown shows "Large"'))
        steps = intent.plan(content, "/")
        self.assertEqual([s["action"] for s in steps], [
            "open", "open", "expect_url", "fill", "click", "expect_text",
            "fill", "expect_value", "select", "expect_value"])
        self.assertEqual(steps[3]["selector"], "City")
        self.assertEqual(steps[3]["value"], "Paris, France")
        self.assertEqual(steps[7]["value"], "")
        self.assertEqual(steps[8]["selector"], "Size")

    def test_negations_do_not_change_quoted_text_or_invert_states(self):
        content = case(("在“上海”输入框输入“浦东”", "上海输入框应显示“浦东”"),
                       ("点击“查询”", "页面应显示“不可配送”，页面应不显示“可配送”，提交按钮不应可用"))
        steps = intent.plan(content, "/")
        self.assertEqual((steps[1]["selector"], steps[1]["value"]), ("上海", "浦东"))
        self.assertEqual([(s["action"], s["selector"], s["value"]) for s in steps[-3:]],
                         [("expect_text", "", "不可配送"), ("expect_hidden", "可配送", ""),
                          ("expect_disabled", "提交", "")])
        with self.assertRaises(ValueError):
            intent.plan(case(("点击“查询”", "保存按钮不应禁用")), "/")
        with self.assertRaises(ValueError):
            intent.validate(case(('Untick "Delivery"', 'The page should show "OK"')), "/",
                            [dict(source_step=1, action="check", selector="Delivery"),
                             dict(source_step=1, action="expect_text", value="OK")])

    def test_reject_unclear_later_step_without_returning_partial_plan(self):
        for action, expected in (("按实际情况处理订单", "业务正常"), ("不要点击“查询”", "页面显示“正确”"),
                                 ("点击“查询”", "符合预期"), ("点击“查询”", "不可提交"),
                                 ("访问 //other.invalid", "页面显示“正确”"), ("点击“查询”", "页面显示“缺少引号")):
            with self.subTest(action=action, expected=expected), self.assertRaises(ValueError):
                intent.plan(case(("打开首页", "页面显示“配送查询”"), (action, expected)), "/")
        with self.assertRaises(ValueError):
            intent.plan(case(("，".join(["点击“帮助”"] * 47), "页面显示“帮助”")), "/")

    def test_unsupported_preconditions_or_sensitive_input_fail_before_planning(self):
        for content in (case(("点击“查询”", "显示“记录”"), precondition="用户已登录"),
                        case(("在密码框输入“示例数据”", "显示“完成”")),
                        case(("点击“查询”", "显示“记录”"), precondition="需要验证码")):
            with self.assertRaises(ValueError):
                intent.ensure_safe(content)

    def test_model_may_disambiguate_unfamiliar_words_without_adding_actions(self):
        content = case(("轻触『查询』以核对配送范围", "页面显示『可配送』"))
        with self.assertRaises(ValueError):
            intent.plan(content, "/")
        model = [dict(source_step=1, action="click", selector="查询"),
                 dict(source_step=1, action="expect_text", value="可配送")]
        self.assertEqual([s["action"] for s in intent.validate(content, "/", model)], ["open", "click", "expect_text"])
        for change in ({"selector": "配送范围"}, {"action": "open", "path": "/other"},
                       {"source_step": True}, {"script": "test"}, {"action": "evaluate"}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                intent.validate(content, "/", [model[0] | change, model[1]])

    def test_model_cannot_drop_reorder_weaken_or_invert_approved_steps(self):
        content = case(("在城市输入框输入“上海”", "城市输入框显示“上海”"),
                       ("点击“查询”按钮", "页面不显示“配送异常”"))
        source = intent.plan(content, "/")[1:]
        for altered in (source[1:], source[:-1], source[::-1], source + [source[-1]]):
            with self.assertRaises(ValueError):
                intent.validate(content, "/", altered)
        for index, change in ((0, {"value": "北京"}), (0, {"selector": "上海"}),
                              (1, {"action": "expect_visible"}), (3, {"action": "expect_visible"}),
                              (3, {"source_step": 1})):
            wrong = deepcopy(source)
            wrong[index].update(change)
            with self.assertRaises(ValueError):
                intent.validate(content, "/", wrong)
