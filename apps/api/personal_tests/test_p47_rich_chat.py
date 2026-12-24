"""Anonymous chat from a deep link. Chromium fulfills every request in memory."""
import os
import unittest
from unittest.mock import patch

from apps.api.app.personal import (cycle_dynamic, cycle_environment as sessions, cycle_first_turn,
                                   cycle_intent, cycle_login, cycle_login_ui, cycle_ui_agent, cycle_ui_decision,
                                   cycle_ui_runner as runner)
from apps.api.personal_tests.test_p28_exweb import choose
from apps.api.personal_tests.test_p47_simple_contract import ACTION, EXPECTED

ORIGIN = "https://gemini.google.com"
ENTRY = "/app/0123456789abcdef"
PAGE = """<!doctype html><meta charset=utf-8><link rel=icon href="data:,">
<main>
  <button>登录</button><a aria-disabled=true href="/app">发起新对话</a>
  <chat-window>
    <modular-zero-state>欢迎</modular-zero-state>
    <rich-textarea><div contenteditable=true role=textbox aria-label="为 Gemini 输入提示"><p><br></p></div></rich-textarea>
    <button hidden aria-label="发送"></button>
  </chat-window>
</main>
<script>
const pane=document.querySelector('chat-window'), send=pane.querySelector('button'),
      edit=pane.querySelector('[role=textbox]');
edit.oninput=()=>{send.hidden=false};
send.onclick=()=>{
    document.querySelector('modular-zero-state').remove();
    send.hidden=true;
    const user=document.createElement('user-query');
    user.textContent=edit.innerText;
    edit.innerHTML='<p><br></p>';
    pane.append(user);
    history.pushState({}, '', '/app/fedcba9876543210');
    pane.insertAdjacentHTML('beforeend','<model-response>助手说<message-content><p>春日</p></message-content></model-response>');
};
</script>"""


@unittest.skipUnless(os.environ.get("NASUS_PERSONAL_CHROMIUM"), "Requires local Chromium.")
class RichChat(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from playwright.async_api import async_playwright
        pw = await self.enterAsyncContext(async_playwright())
        browser = await runner._launch(pw)
        self.addAsyncCleanup(browser.close)
        self.page = await browser.new_page()
        self.calls = []
        self.html = PAGE

        async def mock(route):
            self.calls.append(route.request.url)
            await route.fulfill(content_type="text/html", body=self.html)

        await self.page.route("**/*", mock)
        self.enterContext(patch.object(cycle_ui_decision, "decide", side_effect=lambda _ws, _ref, view, **_: choose(view)))

    async def run_link(self):
        await self.page.context.route("**/*", cycle_login._parked)
        content = dict(steps=[dict(action=ACTION, expected=EXPECTED)])
        nav = cycle_ui_agent.Navigator(None, "stub", cycle_dynamic.State().experience, lambda _: None)
        case = dict(case_id="simple", auto_ui=True, entry_path=ENTRY, content=content,
                    environment=dict(mode="fresh", instance="AC-001"), _instances=sessions.Instances(),
                    steps=cycle_intent.plan(content, ENTRY), _navigator=nav)
        result = await cycle_login_ui.execute(self.page, ORIGIN, case, lambda _: None, allow_writes=True,
                                              frame=lambda *_: None, stopping=lambda: False, confirmed_entry=ORIGIN+"/app")
        self.assertEqual(self.calls, [ORIGIN + ENTRY])
        return result, nav

    async def test_confirmed_blank_landing_gets_one_new_reply_without_a_title(self):
        self.html += "<script>history.replaceState({}, '', '/app')</script>"
        result, nav = await self.run_link()
        self.assertEqual(result["status"], "passed", result)
        self.assertEqual([s["action"] for s in result["steps"]], ["open", "send", "expect_reply"])
        self.assertEqual([row["action"] for row in nav.trace], ["ready", "composer", "submit"])
        self.assertIn("bound_id", nav.trace[0]["evidence"])
        self.assertNotIn("春日", str(result))
        self.assertNotIn("fedcba9876543210", str(result))

    async def test_slow_answer_extends_observation_once_without_submitting_twice(self):
        self.html += """<script>
            history.replaceState({}, '', '/app');
            const finish = send.onclick;
            send.onclick=()=>{
                send.hidden = true;
                const stop = document.createElement('button');
                stop.textContent = '停止生成';
                pane.append(stop);
                setTimeout(()=>{stop.remove(); finish()}, 1800);
            };
        </script>"""
        with patch.object(runner, "REPLY_SECONDS", 1), patch.object(cycle_dynamic, "_STREAM_GRACE_SECONDS", 6):
            result, nav = await self.run_link()
        self.assertEqual(result["status"], "passed", result)
        self.assertEqual(sum(r["action"] == "submit" for r in nav.trace), 1)

    async def test_id_from_original_deep_link_cannot_be_reused_after_redirect(self):
        self.html = PAGE.replace("fedcba9876543210", "0123456789abcdef")
        self.html += "<script>history.replaceState({}, '', '/app')</script>"
        result, nav = await self.run_link()
        self.assertEqual(result["status"], "unverified", result)
        self.assertIn("历史记录", result["summary"])
        self.assertEqual(sum(r["action"] == "submit" for r in nav.trace), 1)

    async def test_blank_rich_editor_is_distinct_from_a_draft_or_an_attachment(self):
        await self.page.goto(ORIGIN + "/app")
        self.assertEqual(await cycle_login_ui._surface(self.page, ORIGIN), "login_label")
        self.assertTrue(await cycle_first_turn._editor(self.page, ""))
        for html in ("<p> </p>", "<p>草稿</p>", '<img alt="attachment"><br>'):
            await self.page.get_by_role("textbox").evaluate("(el,h) => el.innerHTML=h", html)
            self.assertFalse(await cycle_first_turn._editor(self.page, ""))
        await self.page.evaluate("document.querySelector('main').insertAdjacentHTML('beforeend','<input type=password>')")
        self.assertEqual(await cycle_login_ui._surface(self.page, ORIGIN), "login_form")

    async def test_no_echo_or_response_label_counts_as_an_answer(self):
        await self.page.goto(ORIGIN + "/app")
        await self.page.set_content("<user-query>问题</user-query><model-response>助手说</model-response>")
        self.assertEqual(await cycle_dynamic._latest(self.page), (0, ""))
        await self.page.set_content("<model-response><message-content>正在思考…</message-content></model-response>")
        self.assertEqual((await cycle_dynamic._latest(self.page))[1], "")
        await self.page.goto("http://127.0.0.1:8181" + ENTRY)
        self.assertFalse(await sessions._active(self.page, strict=True))
