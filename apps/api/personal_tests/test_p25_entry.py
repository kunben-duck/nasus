"""P25 entry exploration on a disposable page. No model or external service."""
from http.server import ThreadingHTTPServer
import os
from threading import Thread
import unittest
from unittest.mock import AsyncMock, Mock, patch

from apps.api.app.personal import cycle_entry, cycle_ui_runner as runner
from apps.api.personal_tests.test_cycle_anchors import Pages


@unittest.skipUnless(os.environ.get("NASUS_PERSONAL_CHROMIUM"), "Requires local Chromium.")
class DiscoverEntry(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.site = cls.enterClassContext(ThreadingHTTPServer(("127.0.0.1", 0), Pages))
        cls.site.pages, cls.site.calls = {"/": "<p>ready</p>"}, []
        cls.origin = f"http://127.0.0.1:{cls.site.server_port}"
        Thread(target=cls.site.serve_forever, args=(.02,), daemon=True).start()
        cls.addClassCleanup(cls.site.shutdown)

    async def asyncSetUp(self):
        self.page, self.scope = await self.enterAsyncContext(runner.isolated_page(
            self.origin, True, lambda: False, None))
        await self.page.goto(self.origin)
        self.progress = []
        self.experience = Mock()
        self.experience.preferred.return_value = ""

    async def discover(self, html, *, blank=None):
        await self.page.set_content(html + """<script>
          window.actions = [];
          document.onclick = e => { e.preventDefault(); actions.push(e.target.id) };
        </script>""")
        return await cycle_entry.discover(self.page, self.scope, self.progress.append, self.experience, blank=blank)

    async def test_variants_only_resolve_the_approved_target(self):
        for expected, html in (
            ("role", '<button id=new>新建对话 (Ctrl+Shift+O)</button>'),
            ("role", '<a href="/chat/new" id=new>New conversation</a>'),
            ("role", '<button id=new aria-label="新会话">+</button>'),
            ("label", '<button id=new title="新建对话">+</button>'),
            ("label", '<button id=new><span title="新建对话">+</span></button>'),
            ("testid", '<button id=new data-testid="new-chat-button">+</button>'),
            ("custom", '<div id=new onclick="void 0"><span>新建对话</span></div>'),
            ("custom", '<div id=new style="cursor: pointer"><span>创建新会话</span></div>'),
        ):
            with self.subTest(html=html):
                handle, strategy = await self.discover(html)
                self.assertEqual(strategy, expected)
                self.assertEqual(await handle.get_attribute("id"), "new")
                self.assertFalse(await self.page.evaluate("actions"))

    async def test_experience_never_resolves_ambiguity_or_obsolete_controls(self):
        self.experience.preferred.return_value = "testid"
        with self.assertRaisesRegex(runner._Unavailable, "多个"):
            await self.discover('<button data-testid="new-chat">+</button><div onclick="void 0">新建对话</div>')
        handle, strategy = await self.discover('<button data-testid="new-chat">删除</button>'
                                               '<button title="新建会话" id=new>+</button>')
        self.assertEqual(strategy, "label")
        self.assertEqual(await handle.get_attribute("id"), "new")
        _, strategy = await self.discover('<button data-testid="new-chat">新建对话</button>')
        self.assertEqual(strategy, "testid")
        self.assertTrue(any("项目经验" in item for item in self.progress))
        self.assertFalse(await self.page.evaluate("actions"))

    async def test_stale_site_ready_signal_one_expansion_and_lazy_render(self):
        handle, _ = await self.discover("""
          <main aria-busy=true>
            <button id=expand title="展开侧边栏" onclick="setTimeout(()=>panel.hidden=false,2800)">☰</button>
            <aside hidden id=panel><button id=new title="新建会话">+</button></aside>
          </main><script>setTimeout(()=>document.querySelector("main").removeAttribute('aria-busy'), 300)</script>""")
        self.assertEqual(await self.page.evaluate("actions"), ["expand"])
        await cycle_entry.activate(self.page, self.scope, handle)
        self.assertEqual(await self.page.evaluate("actions"), ["expand", "new"])
        self.assertEqual(sum("展开侧栏" in item for item in self.progress), 1)

    async def test_recover_rerender_before_click_and_reject_purpose_changes(self):
        pinned, _ = await self.discover('<button id=old title="新建对话">+</button>')
        await self.page.evaluate("""old.outerHTML = '<div id=new onclick="void 0">新建会话</div>'""")
        await cycle_entry.activate(self.page, self.scope, pinned)
        self.assertEqual(await self.page.evaluate("actions"), ["new"])
        new, _ = await self.discover('<button id=old data-testid="new-chat">+</button>')
        await self.page.evaluate("old.innerText = '删除'")
        with self.assertRaisesRegex(runner._Unavailable, "已经改变"):
            await cycle_entry.activate(self.page, self.scope, new)
        self.assertFalse(await self.page.evaluate("actions"))

    async def test_click_still_requires_scope_and_an_empty_draft(self):
        for diagnostic, html in (
            ("同页控件", '<a href="https://example.invalid/new">新建对话</a>'),
            ("草稿", '<textarea>private-unsent</textarea><button>新建会话</button>'),
            ("同页控件", '<form><button>新建对话</button></form>'),
        ):
            with self.subTest(html=html):
                pinned, _ = await self.discover(html)
                with self.assertRaisesRegex(runner._Unavailable, diagnostic):
                    await cycle_entry.activate(self.page, self.scope, pinned)
                self.assertFalse(await self.page.evaluate("actions"))
        pinned, _ = await self.discover('<button>新建会话</button>')
        self.scope.allow_writes = False
        with self.assertRaisesRegex(runner._Unavailable, "写入授权"):
            await cycle_entry.activate(self.page, self.scope, pinned)
        self.assertFalse(await self.page.evaluate("actions"))

    async def test_blank_state_wins_and_never_clicks(self):
        check = AsyncMock(side_effect=[False, True])
        self.assertEqual(await self.discover('<button>展开侧边栏</button>', blank=check), (None, "blank"))
        self.assertFalse(await self.page.evaluate("actions"))

    async def test_untrusted_controls_and_login_do_not_trigger_input(self):
        for diagnostic, html in (
            ("登录", '<input type=password><button>新建会话</button>'),
            ("登录", '<h1>扫码登录</h1>'),
            ("仍在加载", '<main aria-busy="true"><button>新建会话</button></main>'),
            ("尚未启用", '<button disabled>新建会话</button>'),
            ("草稿", '<textarea>private-unsent</textarea><button>展开侧边栏</button>'),
            ("未识别", '<button>+</button><button data-chat-id="private-chat">新对话</button>'
                      '<a href="/#/chat/private-chat">新建对话</a><div>新建对话</div>'
                      '<aside><div data-chat-id="private"><button title="新建会话">+</button></div></aside>'
                      '<div class=conversation-item><div onclick="void 0">新对话</div></div>'
                      '<button aria-labelledby=wrong data-testid="new-chat">+</button><span id=wrong>删除</span>'
                      '<div data-nasus-mask><button>新建会话</button></div>'
                      '<div data-role=assistant><button>新建对话</button></div>'
                      '<button data-testid="new-chat">删除历史</button>'),
        ):
            with self.subTest(html=html), patch.object(runner, "ACTION_SECONDS", .85):
                with self.assertRaisesRegex(runner._Unavailable, diagnostic) as issue:
                    await self.discover(html)
                self.assertNotIn("private", str(issue.exception) + str(self.progress))
                self.assertFalse(await self.page.evaluate("actions"))
