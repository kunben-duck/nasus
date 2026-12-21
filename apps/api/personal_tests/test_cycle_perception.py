"""P6 local observations and revalidation using only disposable pages."""
import os
import unittest

from apps.api.app.personal import cycle_perception as view, cycle_ui_runner as runner

ORIGIN = "http://127.0.0.1:17173"


def find(scene, action, name):
    return view.match(scene, {"action": action, "selector": name})


class Matching(unittest.TestCase):
    def test_literal_and_alias_collisions_are_not_solved_by_position(self):
        for action, selector, role, other in (
            ("fill", "城市", "textbox", "配送城市"), ("click", "查询", "button", "检索"),
            ("fill", "订单号", "textbox", "订单编号"), ("fill", "关键词", "textbox", "关键字")
        ):
            scene = view.Scene((view.Control("C1", role, selector), view.Control("C2", role, other)), (), "state")
            with self.subTest(label=selector), self.assertRaises(runner._Unavailable):
                find(scene, action, selector)

    def test_no_partial_names_or_generic_write_aliases(self):
        scene = view.Scene((view.Control("C1", "button", "保存草稿"),
                            view.Control("C2", "button", "提交"),
                            view.Control("C3", "button", "查询订单详情"),
                            view.Control("C4", "textbox", "收货城市")), (), "state")
        self.assertIsNone(find(scene, "click", "保存"))
        self.assertIsNone(find(scene, "click", "确定"))
        self.assertIsNone(find(scene, "click", "查询"))
        self.assertIsNone(find(scene, "check", "收货城市"))
        self.assertEqual(find(scene, "fill", "城市").ref, "C4")


@unittest.skipUnless(os.environ.get("NASUS_PERSONAL_CHROMIUM"), "Browser required")
class Observation(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from playwright.async_api import async_playwright
        pw = await self.enterAsyncContext(async_playwright())
        browser = await runner._launch(pw)
        self.addAsyncCleanup(browser.close)
        self.page = await browser.new_page(viewport={"width": 1280, "height": 800})
        await self.page.route("**/*", lambda route: route.fulfill(body="<!doctype html><main></main>", content_type="text/html"))
        await self.page.goto(ORIGIN)

    async def show(self, html):
        await self.page.set_content('<!doctype html><meta charset="utf-8">' + html)
        return await view.observe(self.page, ORIGIN)

    async def test_never_observe_values_hidden_nodes_or_login_data(self):
        scene = await self.show("""
          <h1>配送中心<span hidden>PRIVATE</span></h1>
          <h2 data-nasus-mask>PRIVATE</h2>
          <input type=password aria-label="PRIVATE">
          <input autocomplete=one-time-code aria-label="PRIVATE">
          <input type=file title="PRIVATE">
          <input style="opacity:0" placeholder="PRIVATE">
          <div hidden><button>PRIVATE</button></div>
          <button aria-hidden=true>PRIVATE</button>
          <input type=hidden placeholder="PRIVATE">
          <input placeholder="请输入收货城市" value="PRIVATE">
          <textarea aria-label="备注">PRIVATE</textarea>
          <textarea id=text>PRIVATE</textarea><input aria-labelledby=text>
          <div contenteditable=true aria-label="描述">PRIVATE</div>
          <button>确认支付</button>
          <a href="/product?order=PRIVATE">业务入口</a>
          <p>PRIVATE</p>
        """)
        self.assertNotIn("PRIVATE", repr(scene))
        self.assertNotIn("支付", repr(scene))
        self.assertEqual(scene.headings, ("配送中心",))
        city = find(scene, "fill", "城市")
        self.assertEqual(city.name, "请输入收货城市")
        locator = await view.resolve(self.page, ORIGIN, city)
        await locator.fill("上海")
        self.assertEqual((await view.observe(self.page, ORIGIN)).fingerprint, scene.fingerprint)

    async def test_navigation_excludes_foreign_links_forms_and_bad_actions(self):
        scene = await self.show("""
          <nav><button type="button" aria-expanded="false">所有应用</button></nav>
          <button type="button">配送中心</button>
          <details><summary>快捷入口</summary><a href="/orders">折叠菜单</a></details>
          <a href="/orders">订单列表</a><a href="//elsewhere.invalid/delivery">外站入口</a>
          <a href="/logout">退出入口</a><a href="/orders" target="_blank">弹窗入口</a>
          <a href="/#/login">账号入口</a><a href="/#/logout">旧菜单</a>
          <form><button>业务中心</button></form>
          <form action="https://elsewhere.invalid/"><button>外站表单</button></form>
          <button type=submit>另一个菜单</button><nav><button>保存入口</button></nav>
          <div role=menuitem>订单管理</div><button role=tab>配送查询</button>
          <nav><button>清空所有</button></nav>
        """)
        self.assertTrue(all(c.box[2] > 0 and c.box[3] > 0 for c in scene.controls))
        self.assertIsNone(find(scene, "click", "外站表单"))
        entries = [c for c in scene.controls if c.nav]
        self.assertEqual([c.name for c in entries], ["所有应用", "配送中心", "快捷入口", "订单列表", "订单管理", "配送查询"])
        self.assertIs(entries[0].expanded, False)
        for c in entries:
            self.assertEqual(await (await view.resolve(self.page, ORIGIN, c)).count(), 1)
        with self.assertRaises(runner._Unavailable):
            await view.observe(self.page, "http://127.0.0.1:17174")

    async def test_rebind_after_remount_but_never_on_ambiguous_or_changed_target(self):
        scene = await self.show('<label for=original>订单编号：</label><input id=original><button>搜索</button>')
        field = find(scene, "fill", "订单号")
        search = find(scene, "click", "查询")
        remounted = await self.show('<button>搜索</button><label for=new>订单编号：</label><input id=new>')
        self.assertEqual(scene.fingerprint, remounted.fingerprint)
        await (await view.resolve(self.page, ORIGIN, field)).fill("A1001")
        await (await view.resolve(self.page, ORIGIN, search)).click()
        await self.show('<button>搜索</button><button>搜索</button>')
        with self.assertRaises(runner._Unavailable):
            await view.resolve(self.page, ORIGIN, search)
        await self.show('<button disabled>搜索</button>')
        with self.assertRaises(runner._Unavailable):
            await view.resolve(self.page, ORIGIN, search)
        await self.show('<button>搜索订单</button>')
        with self.assertRaises(runner._Unavailable):
            await view.resolve(self.page, ORIGIN, search)

    async def test_wrapped_native_select_keeps_its_label_after_selecting(self):
        for attr in ("", "size=2"):
            with self.subTest(attr=attr):
                scene = await self.show(f'<label>目的城市<select {attr}><option>北京</option><option>上海</option>'
                                        '</select></label><button>查找</button>')
                city = find(scene, "select", "城市")
                self.assertEqual(city.name, "目的城市")
                self.assertNotIn("北京", repr(scene))
                self.assertNotIn("上海", repr(scene))
                await (await view.resolve(self.page, ORIGIN, city)).select_option(label="上海")
                self.assertEqual((await view.observe(self.page, ORIGIN)).fingerprint, scene.fingerprint)
                self.assertEqual(await (await view.resolve(self.page, ORIGIN, city)).count(), 1)
                await (await view.resolve(self.page, ORIGIN, find(scene, "click", "查询"))).click()

    async def test_aliases_and_accessible_labels(self):
        for markup in ['<input aria-label="配送城市">', '<label>城市名称<input></label>',
                       '<label>城市</label><input>', '<span id=l>城市</span><input aria-labelledby=l>',
                       '<input placeholder="请输入城市">', '<input title="收货城市">']:
            with self.subTest(markup=markup):
                scene = await self.show(markup + '<button aria-label="立即查询"><i>⌕</i></button>')
                field = find(scene, "fill", "城市")
                await (await view.resolve(self.page, ORIGIN, field)).fill("上海")
                await (await view.resolve(self.page, ORIGIN, find(scene, "click", "查询"))).click()
