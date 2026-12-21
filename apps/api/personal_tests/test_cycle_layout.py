"""Verify active regions, visible label binding and one-shot ARIA list selection."""
from io import BytesIO
import os
import unittest
from unittest.mock import AsyncMock, Mock, patch

from PIL import Image, ImageDraw

from apps.api.app.personal import cycle_layout, cycle_perception as view, cycle_targets, cycle_ui_runner as runner


ORIGIN = "http://127.0.0.1:17933"


class Layout(unittest.TestCase):
    def test_scoped_selectors_do_not_fall_back_to_unrelated_controls(self):
        for request, kind, key, name in (
            ("A1001行的编辑", "row", "A1001", "编辑"),
            ("A1001/审批", "either", "A1001", "审批"),
            ("收件人中的城市", "area", "收件人", "城市"),
            ("地址", "", "", "地址"),
        ):
            self.assertEqual(cycle_layout.split_selector(request), (kind, key, name))
        scene = view.Scene((view.Control("C1", "button", "编辑"),), (), "state")
        self.assertIsNone(view.match(scene, {"action": "click", "selector": "A1001行的编辑"}))

    def test_reasons_do_not_echo_identifiers(self):
        chosen = view.Control("C1", "button", "编辑", region="row", request="A1001行的编辑")
        self.assertNotIn("A1001", repr(chosen))
        self.assertEqual(view.visual_reason(chosen), "核对了指定表格行")
        combo = view.Control("C2", "combobox", "城市", region="dialog", visual=True)
        self.assertIn("弹窗", view.visual_reason(combo))
        self.assertIn("相邻标签", view.visual_reason(combo))
        self.assertIn("组合框", view.visual_reason(combo))
        scene = view.Scene((combo,), (), "state")
        self.assertEqual(view.match(scene, {"action": "select", "selector": "城市"}), combo)
        self.assertIsNone(view.match(scene, {"action": "click", "selector": "城市"}))


class PixelEvidence(unittest.IsolatedAsyncioTestCase):
    async def test_only_high_contrast_small_local_crop_is_accepted(self):
        page = Mock()
        page.screenshot = AsyncMock()
        for ink in ("black", "#fdfdfd", "white"):
            with self.subTest(ink=ink), BytesIO() as buf:
                image = Image.new("RGB", (48, 16), "white")
                ImageDraw.Draw(image).text((0, 0), "Title", fill=ink)
                image.save(buf, format="PNG")
                page.screenshot.return_value = buf.getvalue()
                if ink == "black":
                    await cycle_layout.verify_label(page, (2, 3, 48, 16))
                    self.assertEqual(page.screenshot.await_args.kwargs["clip"], dict(x=2, y=3, width=48, height=16))
                    self.assertNotIn("path", page.screenshot.await_args.kwargs)
                else:
                    with self.assertRaises(runner._Unavailable):
                        await cycle_layout.verify_label(page, (2, 3, 48, 16))
        page.screenshot.reset_mock()
        with self.assertRaises(runner._Unavailable):
            await cycle_layout.verify_label(page, (0, 0, 1200, 800))
        page.screenshot.assert_not_called()
        page.screenshot.side_effect = OSError("private")
        with self.assertRaises(runner._Unavailable) as error:
            await cycle_layout.verify_label(page, (2, 3, 48, 16))
        self.assertNotIn("private", str(error.exception))


@unittest.skipUnless(os.environ.get("NASUS_PERSONAL_CHROMIUM"), "Requires a local Chromium")
class BrowserLayout(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from playwright.async_api import async_playwright
        pw = await self.enterAsyncContext(async_playwright())
        browser = await runner._launch(pw)
        self.addAsyncCleanup(browser.close)
        self.page = await browser.new_page(viewport={"width": 1280, "height": 800})
        await self.page.route("**/*", lambda route: route.fulfill(body="<main></main>", content_type="text/html"))
        await self.page.goto(ORIGIN)

    async def show(self, markup):
        await self.page.set_content('<!doctype html><meta charset="utf-8">' + markup)

    async def target(self, action, selector):
        scene = await view.observe(self.page, ORIGIN, selector)
        control = view.match(scene, dict(action=action, selector=selector))
        self.assertIsNotNone(control)
        return control, await view.resolve(self.page, ORIGIN, control)

    async def test_modal_blocks_background_and_layout_is_rechecked(self):
        await self.show("""
            <label>标题<input id=old></label><button>提交</button>
            <dialog><div><span>标题</span> <input id=new></div><button>提交</button></dialog>
            <script>document.querySelector('dialog').showModal()</script>
        """)
        field, target = await self.target("fill", "标题")
        self.assertEqual(field.region, "dialog")
        self.assertTrue(field.visual)
        await cycle_targets.perform(self.page, ORIGIN, {"action": "fill", "value": "示例"}, target)
        self.assertEqual(await self.page.locator("#old").input_value(), "")
        self.assertEqual(await self.page.locator("#new").input_value(), "示例")
        button, submit = await self.target("click", "提交")
        self.assertEqual(button.region, "dialog")
        await self.page.locator("dialog").evaluate("el => el.close()")
        self.assertEqual(await submit.count(), 0)
        with self.assertRaises(runner._Unavailable):
            await view.resolve(self.page, ORIGIN, field)

    async def test_no_action_on_white_text_with_a_white_background(self):
        await self.show('<div style="background:white"><span style="color:white">标题</span> <input></div>')
        with self.assertRaises(runner._Unavailable):
            await self.target("fill", "标题")

    async def test_ambiguity_sensitive_fields_and_covered_controls_are_excluded(self):
        for markup in (
            '<div><span>标题</span> <span>别名</span><input></div>',
            '<div><span>标题</span> <input><input></div>',
            '<div><span>标题</span><input type=password></div>',
            '<div><span>标题</span><input aria-label="另一个"></div>',
            '<div><span style="visibility:hidden">标题</span><input></div>',
            '<div><span>标题</span><input data-nasus-mask></div>',
            '<div><span>标题</span><input></div><div style="position:fixed;inset:0;background:white"></div>',
        ):
            with self.subTest(markup=markup):
                await self.show(markup)
                scene = await view.observe(self.page, ORIGIN, "标题")
                self.assertIsNone(view.match(scene, dict(action="fill", selector="标题")))

    async def test_match_exact_row_cell_and_section_legend_and_invalidate_duplicates(self):
        await self.show("""
          <table><tbody>
            <tr><td>A10010</td><td><button>编辑</button></td></tr>
            <tr><td>A1001</td><td><button id=correct>编辑</button></td></tr>
          </tbody></table>
          <fieldset><legend>收件人</legend><label>城市<input id=destination></label></fieldset>
          <fieldset><legend>寄件人</legend><label>城市<input></label></fieldset>
        """)
        with self.assertRaises(runner._Unavailable):
            await self.target("click", "编辑")
        row, button = await self.target("click", "A1001行的编辑")
        self.assertEqual(row.region, "row")
        self.assertEqual(await (await button.element_handle()).get_attribute("id"), "correct")
        area, field = await self.target("fill", "收件人中的城市")
        self.assertEqual(area.region, "area")
        self.assertEqual(await (await field.element_handle()).get_attribute("id"), "destination")
        await self.page.locator("td").first.evaluate('el => el.textContent = "A1001"')
        self.assertEqual(await button.count(), 0)
        with self.assertRaises(runner._Unavailable):
            await view.resolve(self.page, ORIGIN, row)

    async def test_only_valid_local_disclosures_can_be_opened_after_a_business_step(self):
        await self.show("""
          <details><summary>工单详情</summary>正文</details>
          <button role=tab aria-selected=false aria-controls=next>工单处理</button>
          <section id=next role=tabpanel hidden></section>
          <button aria-expanded=false aria-controls=more>配送管理</button><div id=more hidden></div>
          <button aria-expanded=false aria-controls=absent>配送服务</button>
          <a role=tab aria-selected=false aria-controls=next href="/elsewhere">物流详情</a>
          <button role=tab aria-selected=false aria-controls=shown>发票</button>
          <section role=tabpanel id=shown>正文</section>
          <form><button aria-expanded=false aria-controls=more>配送列表</button></form>
        """)
        scene = await view.observe(self.page, ORIGIN)
        self.assertEqual([c.name for c in scene.controls if c.disclosure], ["工单详情", "工单处理", "配送管理"])
        tab = next(c for c in scene.controls if c.role == "tab")
        await self.page.locator("#next").evaluate("el => el.hidden = false")
        with self.assertRaises(runner._Unavailable):
            await view.resolve(self.page, ORIGIN, tab)

    async def test_custom_listbox_rejects_ambiguous_and_unrelated_options(self):
        for duplicate in (False, True):
            with self.subTest(duplicate=duplicate):
                await self.show("""
                  <button type=button role=combobox aria-label="城市" aria-controls=choices
                    aria-expanded=false onclick="this.setAttribute('aria-expanded', 'true');
                    document.querySelector('#choices').hidden=false; opens++">请选择</button>
                  <div role=listbox><div role=option onclick="wrong++">上海</div></div>
                  <div role=listbox id=choices hidden>
                    <div role=option onclick="chosen++; this.setAttribute('aria-selected','true')">上海</div>
                  </div>
                  <script>window.chosen = 0; window.wrong = 0; window.opens = 0</script>
                """)
                # set_content keeps the window. Reset and verify all counters
                # independently instead of redeclaring top-level let bindings.
                self.assertEqual(await self.page.evaluate("[opens, chosen, wrong]"), [0, 0, 0])
                if duplicate:
                    await self.page.locator("#choices").evaluate("el => el.innerHTML += el.innerHTML")
                control, target = await self.target("select", "城市")
                self.assertEqual(control.role, "combobox")
                self.assertNotIn("上海", repr(control))
                scope = runner._Traffic(ORIGIN, False, lambda: False)
                if duplicate:
                    with patch.object(runner, "ACTION_SECONDS", 1), self.assertRaises(runner._Unavailable):
                        await view.choose_option(self.page, target, "上海", scope)
                else:
                    await view.choose_option(self.page, target, "上海", scope)
                self.assertEqual(await self.page.evaluate("[opens, chosen, wrong]"), [1, int(not duplicate), 0])
