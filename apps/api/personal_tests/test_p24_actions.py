"""P24 uses native networking. Verify explicit operations before the page receives input."""
from http.server import ThreadingHTTPServer
import os
from threading import Thread
import unittest
from unittest.mock import patch

from apps.api.app.personal import cycle_dynamic, cycle_targets as targets, cycle_ui_runner as runner
from apps.api.personal_tests.test_cycle_anchors import Pages


class ActionsPage(Pages):
    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.server.calls.append(self.path)
        self.send_response(204)
        self.end_headers()


@unittest.skipUnless(os.environ.get("NASUS_PERSONAL_CHROMIUM"), "Requires local Chromium.")
class AgentActions(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.site = cls.enterClassContext(ThreadingHTTPServer(("127.0.0.1", 0), ActionsPage))
        cls.origin = f"http://127.0.0.1:{cls.site.server_port}"
        cls.site.pages = {"/": "<p>Ready</p>"}
        Thread(target=cls.site.serve_forever, args=(.02,), daemon=True).start()
        cls.addClassCleanup(cls.site.shutdown)

    async def asyncSetUp(self):
        from playwright.async_api import async_playwright
        pw = await self.enterAsyncContext(async_playwright())
        browser = await runner._launch(pw)
        self.addAsyncCleanup(browser.close)
        self.page = await browser.new_page()
        self.site.calls = []
        await self.page.goto(self.origin)

    async def control(self, html):
        await self.page.set_content(html + """<script>
            window.activated = false;
            document.onclick = e => { e.preventDefault(); window.activated = true };
        </script>""")
        return await self.page.locator("#action").element_handle(timeout=1000)

    async def test_agent_cannot_click_an_external_link_form_or_popup_even_with_writes(self):
        for html in (
            '<a href="http://127.0.0.1:1/private"><span id=action>查询</span></a>',
            '<a target="_blank" id=action href="/next">查询</a>',
            '<base target="frame"><a id=action href="/next">查询</a>',
            '<form action="http://127.0.0.1:1/private"><button id=action>提交</button></form>',
            '<form><button formaction="http://127.0.0.1:1/private">'
            '<span role=button id=action>提交</span></button></form>',
            '<form id=entry></form><button id=action form=entry formtarget="other">提交</button>',
            '<input id=field type=password><label for=field><span id=action>查询</span></label>',
            '<button data-nasus-mask id=action>查询</button>',
            '<a id=action href="/file" download>查询</a>',
        ):
            with self.subTest(html=html):
                control = await self.control(html)
                with self.assertRaises(runner._Unavailable) as issue:
                    await targets.click(control, writes=True)
                self.assertNotIn("private", str(issue.exception))
                self.assertFalse(await self.page.evaluate("window.activated"))

    async def test_read_only_controls_and_write_grants(self):
        for html in (
            '<button id=action>保存</button>',
            '<button aria-label="查询" id=action>删除</button>',
            '<form method=post><button id=action>查询</button></form>',
            '<form><button formmethod=post id=action>查询</button></form>',
            '<a id=action href="/delete">删除</a>',
        ):
            with self.subTest(html=html):
                control = await self.control(html)
                with self.assertRaisesRegex(runner._Unavailable, "写入授权"):
                    await targets.click(control)
                self.assertFalse(await self.page.evaluate("window.activated"))
                await targets.click(control, writes=True)
                self.assertTrue(await self.page.evaluate("window.activated"))
        for html in ('<form><button id=action>查询</button></form>',
                     '<a id=action href="/register">创建账号</a>'):
            await targets.click(await self.control(html))
            self.assertTrue(await self.page.evaluate("window.activated"))

    async def test_recheck_document_and_implicit_form_submission(self):
        control = await self.control(
            '<form><input id=action><button formaction="http://127.0.0.1:1/">发送</button></form>')
        with self.assertRaises(runner._Unavailable):
            await targets.check_origin(control, "http://127.0.0.1:1")
        with self.assertRaises(runner._Unavailable):
            await targets.activation(control, writes=True, action="enter")

    async def test_page_auto_submit_during_composition_never_triggers_a_second_send(self):
        await self.page.set_content("""
            <textarea oninput="fetch('/auto', {method:'POST', body:this.value})"></textarea>
            <button onclick="fetch('/duplicate', {method:'POST'})">发送</button>
        """)
        scope = runner._Traffic(self.origin, True, lambda: False)
        scope.dynamic = cycle_dynamic.State()
        control = await self.page.locator("textarea").element_handle()
        async with scope.observe(self.page):
            with self.assertRaisesRegex(runner._Unavailable, "未重复发送"):
                await cycle_dynamic._send(self.page, control, scope, "原始测试问题")
            self.assertEqual(scope.composing, "")
        self.assertIn("/auto", self.site.calls)
        self.assertNotIn("/duplicate", self.site.calls)

    async def test_unrelated_page_post_during_composition_does_not_cancel_a_send(self):
        await self.page.set_content("""
            <textarea oninput="fetch('/background', {method:'POST', body:'ping'})"></textarea>
            <button onclick="ask()">发送</button>
            <script>async function ask() {
              await fetch('/query', {method:'POST', body:document.querySelector('textarea').value});
              document.body.insertAdjacentHTML('beforeend', '<div data-role=assistant>巴黎</div>');
            }</script>
        """)
        scope = runner._Traffic(self.origin, True, lambda: False)
        scope.dynamic = cycle_dynamic.State()
        control = await self.page.locator("textarea").element_handle()
        async with scope.observe(self.page):
            await cycle_dynamic._send(self.page, control, scope, "法国的首都是哪座城市？")
            self.assertEqual(scope.dynamic.reply, "巴黎")
        self.assertIn("/background", self.site.calls)
        self.assertEqual(self.site.calls.count("/query"), 1)

    async def test_receipt_requires_the_exact_generated_upload_even_for_same_name_and_size(self):
        scope = runner._Traffic(self.origin, True, lambda: False)
        state = cycle_dynamic.State(require_receipt=True, pending_files=[b"test-file-A"])
        upload = """async text => {
            const form = new FormData();
            form.append('file', new File([text], 'demo.txt'));
            await fetch('/upload', {method:'POST', body:form});
        }"""
        async with state.observe_uploads(self.page):
            await self.page.evaluate(upload, "test-file-B")
            with (patch.object(runner, "ASSERT_SECONDS", .35),
                  self.assertRaisesRegex(runner._Unavailable, "上传响应")):
                await state.check_upload(scope)
            await self.page.evaluate(upload, "test-file-A")
            await state.check_upload(scope)
            self.assertFalse(state.pending_files)
        self.assertEqual(self.site.calls.count("/upload"), 2)
