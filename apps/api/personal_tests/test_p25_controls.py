"""P25. Exercise UI recovery against disposable local controls in Chromium."""
from http.server import ThreadingHTTPServer
import os
from threading import Thread
import unittest
from unittest.mock import patch

from apps.api.app.personal import cycle_dynamic as dynamic, cycle_targets as targets, cycle_ui_runner as runner
from apps.api.personal_tests.test_cycle_anchors import Pages


@unittest.skipUnless(os.environ.get("NASUS_PERSONAL_CHROMIUM"), "Requires local Chromium.")
class ChatControls(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.site = cls.enterClassContext(ThreadingHTTPServer(("127.0.0.1", 0), Pages))
        cls.origin = f"http://127.0.0.1:{cls.site.server_port}"
        cls.site.pages = {"/": "<p>Ready</p>"}
        cls.site.calls = []
        Thread(target=cls.site.serve_forever, args=(.02,), daemon=True).start()
        cls.addClassCleanup(cls.site.shutdown)

    async def asyncSetUp(self):
        from playwright.async_api import async_playwright
        pw = await self.enterAsyncContext(async_playwright())
        browser = await runner._launch(pw)
        self.addAsyncCleanup(browser.close)
        self.page = await browser.new_page()
        await self.page.goto(self.origin)
        self.scope = runner._Traffic(self.origin, True, lambda: False)
        self.state = self.scope.dynamic = dynamic.State()
        await self.enterAsyncContext(self.scope.observe(self.page))
        self.enterContext(patch.object(targets, "RESOLVE_SECONDS", .6))

    async def send(self):
        target = await dynamic.resolve(self.page, "send", "", self.state)
        control = await targets._control(target)
        await dynamic._send(self.page, control, self.scope, "法国的首都是哪座城市？")

    async def click(self, label):
        target = await dynamic.resolve(self.page, dynamic.click_action(self.state, label), label, self.state)
        await targets.perform(self.page, self.origin, dict(action="click", selector=label), target,
                              dialogue=self.state, writes=True)

    async def test_rendered_once_then_replaced_editor_and_late_icon_send(self):
        await self.page.set_content("""
            <textarea placeholder="搜索历史"></textarea>
            <div data-testid="chat-input" contenteditable="plaintext-only" id="editor"></div>
            <button id="submit" title="发送" disabled>➤</button>
            <script>
              window.fills = window.sent = 0;
              document.oninput = () => {
                window.fills++;
                editor.replaceWith(editor.cloneNode(true));
                setTimeout(() => {
                    submit.outerHTML='<button id=submit data-testid="send-message">➤</button>';
                    submit.onclick=()=>{
                        window.sent++;
                        document.body.insertAdjacentHTML('beforeend', '<div data-testid="assistant-reply">巴黎</div>');
                    };
                }, 200);
              };
            </script>""")
        # Prior knowledge about a different version is only a preference.
        self.state.experience._verified = dict(composer="semantic", submit="semantic")
        await self.send()
        self.assertEqual(self.state.reply, "巴黎")
        self.assertEqual(await self.page.evaluate("() => [window.fills, window.sent]"), [1, 1])
        self.assertEqual(await self.page.locator("textarea").input_value(), "")
        self.assertEqual(self.state.experience._observed, dict(composer="attribute", submit="attribute", reply="attribute"))

    async def test_send_button_replaced_after_preview_rechecks_without_retyping(self):
        await self.page.set_content("""
            <textarea aria-label="问题"></textarea><button id=send>发送</button>
            <script>
              window.fills = window.sent = 0;
              document.oninput = () => window.fills++;
              document.onclick = () => {
                  window.sent++;
                  document.body.insertAdjacentHTML('beforeend', '<p data-role=assistant>巴黎</p>');
              };
            </script>""")
        original = dynamic._latest

        async def replace_before_submit(page, **kwargs):
            if not self.state.turns:
                await page.evaluate("""send.outerHTML='<button data-testid="send-message">➤</button>'""")
            return await original(page, **kwargs)

        with patch.object(dynamic, "_latest", replace_before_submit):
            await self.send()
        self.assertEqual(await self.page.evaluate("[window.fills, window.sent]"), [1, 1])
        self.assertEqual(self.state.reply, "巴黎")
        self.assertEqual(self.state.experience._observed["submit"], "attribute")

    async def test_silent_replacement_does_not_retype_or_send(self):
        await self.page.set_content("""
            <textarea id=editor aria-label="问题"></textarea><button id=submit>发送</button>
            <script>
              window.fills = window.sent = 0;
              document.oninput = () => {
                  window.fills++;
                  editor.outerHTML = '<textarea aria-label="问题"></textarea>';
              };
              submit.onclick=()=>window.sent++;
            </script>""")
        with self.assertRaisesRegex(runner._Unavailable, "不一致"):
            await self.send()
        self.assertEqual(await self.page.evaluate("() => [window.fills, window.sent]"), [1, 0])

    async def test_agent_icon_and_custom_option_require_positive_selection_evidence(self):
        await self.page.set_content("""
            <div data-testid=agent-trigger id=agent>🤖</div>
            <div id=choice hidden data-selected=false>知识问答</div>
            <script>
              agent.onclick=()=>choice.hidden=false;
              choice.onclick=()=>choice.dataset.selected='true';
            </script>""")
        self.state.agent_trigger = "Agent"
        await self.click("Agent")
        self.state.agent_name = "知识问答"
        self.assertFalse(await dynamic._agent_selected(self.page, self.state))
        await self.click("知识问答")
        self.assertTrue(await dynamic._agent_selected(self.page, self.state))
        self.assertEqual(self.state.experience._observed, dict(agent="attribute", option="semantic"))

    async def test_preferences_never_resolve_ambiguity_or_override_contradictory_controls(self):
        self.state.experience._verified = dict(submit="attribute")
        for buttons, reason in (
            ('<button data-testid=send-message>➤</button><button>发送</button>', "多个同名"),
            ('<button data-testid=send-message>删除</button>', "冲突"),
            ('<button data-testid=send-message data-nasus-mask>➤</button>', "敏感字段"),
            ('<button data-testid=send-message aria-label="删除">发送</button>', "冲突"),
            ('<form action="http://127.0.0.1:1"><button title="发送">➤</button></form>', "授权页面"),
            ('<div>发送</div>', "冲突"),
        ):
            with self.subTest(buttons):
                await self.page.set_content('<textarea aria-label="问题"></textarea>' + buttons +
                                            '<script>window.sent=0;document.onclick=()=>window.sent++</script>')
                with self.assertRaisesRegex(runner._Unavailable, reason):
                    await self.send()
                self.assertEqual(await self.page.evaluate("window.sent"), 0)

    async def test_never_infer_title_or_reply_from_history_a_user_message_or_notification(self):
        await self.page.set_content("""
            <aside><b data-testid=session-title>旧标题</b></aside>
            <h1>通用标题</h1><div role=status>巴黎</div>
            <div data-role=user><div class=ai-message>巴黎</div></div>""")
        self.assertFalse(await (await dynamic._title(self.page, "会话标题", True)).count())
        self.assertEqual(await dynamic._latest(self.page), (0, ""))
        await self.page.evaluate("""() => document.body.insertAdjacentHTML('beforeend',
            '<div data-testid=session-title>法国首都</div>')""")
        title = await dynamic._title(self.page, "会话标题", True, self.state)
        self.assertEqual(await dynamic._value(title), "法国首都")
        self.assertEqual(self.state.experience._observed, {"title": "attribute"})

    async def test_only_active_chat_controls_survive_history_and_search(self):
        await self.page.set_content("""
            <input><input role=textbox><textarea placeholder="搜索"></textarea>
            <textarea data-nasus-mask aria-label="问题"></textarea>
            <div data-role=user><button>发送</button><div contenteditable=true></div></div>
            <div data-testid=assistant-reply><button>知识问答</button><button>Agent</button></div>
            <section data-testid=conversation-list><button>发送</button></section>""")
        for action, name in (("send", ""), ("submit", ""), ("agent_trigger", "Agent"), ("agent_choice", "知识问答")):
            with self.subTest(action):
                self.assertFalse(await (await dynamic._candidate(self.page, action, name)).count())
        await self.page.evaluate("""() => document.body.insertAdjacentHTML('beforeend',
            '<input aria-label=问题><button title=发送>➤</button>')""")
        self.assertEqual(await (await dynamic.resolve(self.page, "send", "")).get_attribute("aria-label"), "问题")
        self.assertEqual(await (await dynamic.resolve(self.page, "submit", "")).get_attribute("title"), "发送")
