"""Generic, in-memory Chromium fixtures for new conversations and weak login labels."""
import os
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from apps.api.app.personal import (cycle_dynamic, cycle_environment as sessions, cycle_first_turn,
                                   cycle_login_ui, cycle_ui_runner as runner)

ORIGIN = "http://127.0.0.1:8274"
HOME = ORIGIN + "/work/desk"
LEAF = "1c47ab23ee0569bf"
LINK = '<a href="/work/desk" aria-disabled="true">Start a new conversation</a>'
FIELD = '<div role="textbox" contenteditable="true"><p><br></p></div>'
PANE = '<main><button>登录</button>' + LINK + '<section>' + FIELD + '</section></main>'


@unittest.skipUnless(os.environ.get("NASUS_PERSONAL_CHROMIUM"), "Requires local Chromium.")
class SessionSurface(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.page, self.scope = await self.enterAsyncContext(runner.isolated_page(
            ORIGIN, True, lambda: False, None))
        await self.page.route("**/*", lambda route: route.fulfill(content_type="text/html", body="<main></main>"))
        await self.page.goto(HOME)
        self.scope.dynamic = cycle_dynamic.State()
        case = dict(environment=dict(instance="AC-001", mode="fresh"), auto_ui=True, _instances=sessions.Instances())
        self.env = self.scope.environment = sessions.Environment(case, [SimpleNamespace(action="open"),
                                                                       SimpleNamespace(action="send")], True)
        self.probe = cycle_first_turn.FirstTurn(self.env)
        self.probe.allow_missing = True

    async def test_only_current_disabled_link_and_unique_rich_editor_support_an_empty_landing(self):
        for html in (PANE.replace(LINK, ""), PANE.replace('disabled="true"', 'disabled="false"'),
                     PANE.replace('/work/desk', '/work/other'), PANE.replace('/work/desk', 'https://other.invalid/'),
                     PANE.replace('Start a new conversation', 'Current page'), PANE.replace(FIELD, FIELD * 2),
                     PANE.replace(FIELD, '<textarea></textarea>'), PANE.replace(LINK, LINK * 2)):
            with self.subTest(html=html):
                await self.page.set_content(html)
                self.assertNotEqual(await self.page.evaluate(cycle_first_turn._STATE), "welcome")
                self.assertEqual(await cycle_login_ui._surface(self.page, ORIGIN), "login_prompt")
                self.assertFalse(await self.probe.pin(self.page, self.scope))
        for prior in ('<div role="log">旧消息</div>', '<article>旧提问</article><article>旧回答</article>',
                      '<p data-role="assistant">旧回答</p>'):
            with self.subTest(prior=prior):
                await self.page.set_content(PANE.replace(FIELD, prior + FIELD))
                self.assertFalse(await self.probe.pin(self.page, self.scope))

    async def test_login_challenges_override_a_valid_chat_and_temporary_label_can_clear(self):
        await self.page.set_content(PANE)
        self.assertEqual(await cycle_login_ui._surface(self.page, ORIGIN), "login_label")
        for element, code in (('<input type="password">', "login_form"),
                              ('<input autocomplete="one-time-code">', "login_form"),
                              ('<dialog open>请重新登录</dialog>', "login_prompt")):
            await self.page.set_content(PANE + element)
            self.assertEqual(await cycle_login_ui._surface(self.page, ORIGIN), code)
        await self.page.set_content(PANE.replace(LINK, ""))
        traffic = cycle_login_ui._Traffic(self.page, ORIGIN, True, lambda: False, entry=HOME + "/" + LEAF)
        traffic.confirmed_start = HOME
        await self.page.evaluate("link => setTimeout(()=>document.querySelector('main').insertAdjacentHTML("
                                 "'afterbegin',link),400)", LINK)
        await traffic.check_page(self.page)
        self.assertIn("sso_recovered", [o["code"] for o in traffic.observations])

    async def test_disabled_current_link_is_only_a_rendered_status_not_a_click_target(self):
        for ignored in ("inert", 'aria-hidden="true"'):
            status = LINK.replace("<a ", f'<a {ignored} aria-label="Start a new conversation" ')
            await self.page.set_content(PANE.replace(LINK, status))
            self.assertEqual(await cycle_login_ui._surface(self.page, ORIGIN), "login_label")
            self.assertEqual(await self.page.evaluate(cycle_first_turn._STATE), "welcome")
            for hidden in (f'<div {ignored}>{status}</div>', status.replace('<a ', '<a hidden '),
                           status.replace('>Start a new conversation<', '>History<')):
                await self.page.set_content(PANE.replace(LINK, hidden))
                self.assertEqual(await cycle_login_ui._surface(self.page, ORIGIN), "login_prompt")

    async def test_real_first_reply_binds_only_a_same_document_new_child(self):
        await self.page.set_content(PANE.replace(FIELD, FIELD + '<button hidden id="submit">发送</button>') + """
            <script>
            const field=document.querySelector('[role=textbox]'), send=document.getElementById('submit');
            field.oninput=()=>{send.hidden=false};
            window.submissions=0;
            send.onclick=()=>{
                submissions++; send.hidden=true;
                history.pushState({}, '', '/work/desk/1c47ab23ee0569bf');
                const user=document.createElement('p'); user.dataset.role='user';
                user.textContent=field.innerText; field.innerHTML='<p><br></p>';
                document.querySelector('section').append(user);
                user.insertAdjacentHTML('afterend','<div data-role="assistant">独立新回复</div>');
            };
            </script>""")
        self.assertTrue(await self.probe.pin(self.page, self.scope))
        control = await cycle_first_turn.editor_handle(self.page)
        await cycle_dynamic._send(self.page, control, self.scope, "测试提问")
        self.assertEqual(await self.page.evaluate("submissions"), 1)
        self.assertEqual(self.env.marker, LEAF)
        self.assertFalse(await sessions._active(self.page, strict=True))
        await sessions.verify(self.page, self.scope)
        await self.page.evaluate("history.replaceState({}, '', '/work/desk')")
        with self.assertRaises(runner._Unavailable):
            await sessions.verify(self.page, self.scope)

    async def test_weak_label_grace_is_bound_to_sent_question_document_and_editor(self):
        await self.page.set_content(PANE)
        self.assertTrue(await self.probe.pin(self.page, self.scope))
        self.probe.editor = await cycle_first_turn.editor_handle(self.page)
        traffic = cycle_login_ui._Traffic(self.page, ORIGIN, True, lambda: False)
        traffic.environment, traffic.dynamic = self.env, self.scope.dynamic
        traffic.phase, traffic.dynamic.action = "action", "send"
        await self.page.evaluate("url => history.pushState({}, '', url)", HOME + "/" + LEAF)

        async def surface(**kwargs):
            return await cycle_login_ui._surface(self.page, ORIGIN, waiting=traffic._waiting_on_reply, **kwargs)

        self.assertEqual(await surface(), "login_prompt")
        traffic.sending, traffic.dynamic.chat_started, traffic.dynamic.turns = "问题", True, 1
        self.assertEqual(await surface(), "login_label")
        self.assertEqual(await surface(need_chat=True), "login_prompt")
        await self.page.evaluate("document.querySelector('main').insertAdjacentHTML('beforeend','<input type=password>')")
        self.assertEqual(await surface(), "login_form")
        await self.page.locator("input").evaluate("e=>e.remove()")
        with patch.object(cycle_login_ui, "monotonic", return_value=traffic._reply_until + 1):
            self.assertEqual(await surface(), "login_prompt")
        await self.page.get_by_role("textbox").evaluate("e=>e.replaceWith(e.cloneNode(true))")
        self.assertEqual(await surface(), "login_prompt")
        self.assertFalse(self.env.marker)

    async def test_arbitrary_deep_links_never_establish_a_session_or_count_without_a_new_reply(self):
        await self.page.set_content(PANE)
        self.assertTrue(await self.probe.pin(self.page, self.scope))
        for path in ("/billing/" + LEAF, "/work/desk/settings", "/work/desk/" + LEAF + "?q=1",
                     "/work/desk/" + LEAF + "#/detail", "/work/desk/preferences/" + LEAF):
            await self.page.evaluate("url => history.replaceState({}, '', url)", path)
            self.assertFalse(await sessions._active(self.page, strict=True))
            self.assertFalse(await self.page.evaluate(cycle_first_turn._CHILD, HOME))
            with self.assertRaises(runner._Unavailable):
                await self.probe.observe(self.page, self.scope)
        await self.page.evaluate("url => history.replaceState({}, '', url)", HOME + "/" + LEAF)
        self.assertFalse(await self.probe.observe(self.page, self.scope))
        self.scope.dynamic.chat_started, self.scope.dynamic.turns, self.scope.sending = True, 1, "提问"
        with patch.object(runner, "ASSERT_SECONDS", 0), self.assertRaises(runner._Unavailable):
            await self.probe.confirm(self.page, self.scope)
        self.assertFalse(self.env.marker)

    async def test_current_link_on_an_arbitrary_object_does_not_prove_a_blank_conversation(self):
        await self.page.goto(HOME + "/" + LEAF)
        await self.page.set_content(PANE.replace('/work/desk', '/work/desk/' + LEAF))
        self.assertFalse(await sessions._active(self.page, strict=True))
        self.assertFalse(await self.probe.pin(self.page, self.scope))
        self.assertEqual(await cycle_login_ui._surface(self.page, ORIGIN), "login_prompt")

    async def test_old_link_is_a_veto_even_outside_a_semantic_history_list(self):
        await self.page.set_content(PANE + f'<section><a href="./desk/{LEAF}">历史</a></section>')
        self.assertTrue(await self.probe.pin(self.page, self.scope))
        await self.page.evaluate("url => history.replaceState({}, '', url)", HOME + "/" + LEAF)
        with self.assertRaisesRegex(runner._Unavailable, "历史"):
            await self.probe.observe(self.page, self.scope)
        self.assertFalse(self.env.marker)
