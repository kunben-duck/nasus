"""Exercise autonomous matching in a fresh Chromium page with no network target."""
from __future__ import annotations

import os
import unittest
from unittest.mock import patch

from apps.api.app.personal import cycle_targets as targets, cycle_ui_runner as runner


class RouteTests(unittest.TestCase):
    def test_path_and_hash_must_both_match_at_the_same_origin(self):
        host = "http://127.0.0.1:17320"
        path = "/shop#/orders"
        self.assertTrue(targets._url_matches(host, path, host + "/shop?mode=test#/orders"))
        self.assertFalse(targets._url_matches(host, path, host + "/shop#/orders-new"))
        self.assertFalse(targets._url_matches(host, path, "http://127.0.0.1:17321" + path))


@unittest.skipUnless(os.environ.get("NASUS_PERSONAL_CHROMIUM"),
                     "Set NASUS_PERSONAL_CHROMIUM to run the local browser target tests.")
class TargetTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from playwright.async_api import async_playwright
        playwright = await self.enterAsyncContext(async_playwright())
        browser = await runner._launch(playwright)
        self.addAsyncCleanup(browser.close)
        self.page = await browser.new_page()
        self.page.set_default_timeout(1500)
        self.enterContext(patch.object(runner, "ASSERT_SECONDS", 0.4))
        self.enterContext(patch.object(targets, "RESOLVE_SECONDS", 0.45))

    async def step(self, action, name="", value=""):
        step = dict(action=action, selector=name, value=value, method="UI", path="", auto=True)
        locator = await targets.resolve(self.page, step)
        await targets.perform(self.page, "http://127.0.0.1:17320", step, locator)

    async def test_hidden_must_wait_for_delayed_warning(self):
        await self.page.set_content("""<output></output>
            <script>setTimeout(() => document.querySelector('output').textContent='校验失败', 150)</script>""")
        with self.assertRaises(AssertionError):
            await self.step("expect_hidden", "校验失败")

    async def test_dynamic_labels_and_roles_rebind_without_id_or_dom_position(self):
        for position, label in enumerate([
            '<label for="city-1">城市：</label><input id="city-1">',
            '<input aria-label="城市">',
            '<input placeholder="请输入城市">',
            '<label>城市<input></label>',
        ]):
            other = '<input aria-label="地址">'
            markup = (other + label if position % 2 == 0 else label + other)
            await self.page.set_content(markup + """
                <button aria-label="查询" onclick="setTimeout(() => document.querySelector('output').textContent =
                '结果：可配送', 50)">⌕</button><output>等待查询</output>""")
            await self.step("fill", "城市", "上海")
            await self.step("expect_value", "城市", "上海")
            self.assertEqual(await self.page.get_by_label("地址").input_value(), "")
            await self.step("click", "查询")
            await self.step("expect_text", value="可配送")
            await self.step("expect_text", "查询结果", "可配送")

    async def test_ambiguous_action_and_sensitive_controls_are_unverified(self):
        await self.page.set_content("""
            <button onclick="document.title='clicked'">查询</button><button>查询</button>
            <input aria-label="名称"><input aria-label="备注">
            <input type=password aria-label="内容"><input type=file aria-label="附件">
            <button style="display:none">隐藏操作</button>
        """)
        for action, name, value in (("click", "查询", ""), ("fill", "", "a"), ("click", "隐藏操作", ""),
                                    ("fill", "内容", "a"), ("fill", "附件", "a"), ("click", "button", "")):
            with self.subTest(name=name), self.assertRaises(runner._Unavailable):
                await self.step(action, name, value)
        self.assertEqual(await self.page.title(), "")
        self.assertEqual(await self.page.get_by_label("内容").input_value(), "")

    async def test_rerender_before_action_cannot_choose_an_ambiguous_result(self):
        await self.page.set_content("<button>确认</button>")
        step = dict(action="click", selector="确认")
        locator = await targets.resolve(self.page, step)
        await self.page.set_content("<button>确认</button><button>确认</button>")
        with self.assertRaises(runner._Unavailable):
            await targets.perform(self.page, "http://127.0.0.1:17320", step, locator)

    async def test_negation_inputs_hidden_template_and_button_do_not_satisfy_text(self):
        await self.page.set_content("""
          <h1>配送查询</h1><input value="可配送"><textarea>可配送</textarea>
          <select><option>可配送</option></select><button>可配送</button>
          <span hidden>可配送</span><div style="opacity:0">可配送</div>
          <output>不<b>可配送</b></output><p>not available</p>
        """)
        await self.step("expect_text", value="配送查询")
        await self.step("expect_text", value="不可配送")
        await self.step("expect_text", "查询结果", "不可配送")
        for expected in ("可配送", "available"):
            with self.subTest(expected=expected), self.assertRaises(AssertionError):
                await self.step("expect_text", value=expected)

    async def test_state_assertions_select_by_label_and_wait_for_content(self):
        await self.page.set_content("""
            <label>省份<select><option value="01">江苏</option><option value="02">浙江</option></select></label>
            <label><input type=checkbox>同意</label>
            <button disabled>提交</button><div hidden>完成</div>
            <script>setTimeout(() => document.querySelector('div').hidden=false, 100)</script>
        """)
        await self.step("expect_visible", "完成")
        await self.step("expect_hidden", "既往任务")
        await self.step("select", "省份", "浙江")
        await self.step("expect_value", "省份", "浙江")
        await self.step("check", "同意")
        await self.step("expect_checked", "同意")
        await self.step("uncheck", "同意")
        await self.step("expect_unchecked", "同意")
        await self.step("expect_disabled", "提交")
        with self.assertRaises(AssertionError):
            await self.step("expect_enabled", "提交")
