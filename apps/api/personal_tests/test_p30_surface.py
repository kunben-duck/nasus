"""Distinguish active chat turns from preview rows in a disposable browser."""
import os
from types import SimpleNamespace
import unittest

from apps.api.app.personal import (cycle_dynamic, cycle_environment as sessions, cycle_first_turn,
                                   cycle_ui_runner as runner, cycle_ui_transition as transition,
                                   cycle_ui_vision as vision)


@unittest.skipUnless(os.environ.get("NASUS_PERSONAL_CHROMIUM"), "Requires local Chromium.")
class ChatSurface(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.page, self.scope = await self.enterAsyncContext(runner.isolated_page(
            "http://127.0.0.1:8264", True, lambda: False, None))
        await self.page.route("http://127.0.0.1:8264/", lambda route: route.fulfill(body="<main></main>"))
        await self.page.goto("http://127.0.0.1:8264/#/home")
        self.scope.dynamic = cycle_dynamic.State()
        case = dict(environment=dict(instance="AC-001", mode="fresh"), auto_ui=True,
                    _instances=sessions.Instances())
        self.scope.environment = sessions.Environment(case, [SimpleNamespace(action="open"),
                                                             SimpleNamespace(action="send")], True)
        self.probe = cycle_first_turn.FirstTurn(self.scope.environment)

    async def observe(self):
        state = await transition._surface(self.page, self.scope, self.probe)
        frame = await vision.capture(self.page, self.scope)
        self.assertIsNotNone(frame)
        self.assertEqual(state.messages, frame.regions[2] is not None)
        return state, frame

    async def test_collapsing_history_is_not_a_new_chat(self):
        await self.page.set_content("""<aside><div data-role=assistant>预览</div></aside>
          <div class=chat-history-item><span class=user-message>上次提问</span></div>
          <main><h1 class=chat-title>新对话</h1><textarea aria-label="问题"></textarea></main>""")
        before, initial = await self.observe()
        self.assertFalse(before.messages)
        await self.page.evaluate("document.querySelectorAll('aside,.chat-history-item').forEach(e => e.remove())")
        after, final = await self.observe()
        visual = vision.compare(initial, final)
        self.assertTrue(visual["changed"])
        evidence, safe = transition._evidence(before, after, visual, stable=True)
        self.assertNotIn("messages_cleared", evidence)
        self.assertFalse(safe)

    async def test_history_badges_cannot_grant_an_unmarked_page_a_blank_state(self):
        await self.page.set_content("""<div class=conversation-item data-chat-id=old data-chat-state=new>
            <b class=chat-title>新对话</b></div>
          <main><h1 class=chat-title>新对话</h1><textarea aria-label="问题"></textarea></main>""")
        self.assertEqual(await sessions._title(self.page), "新对话")
        self.assertEqual(await cycle_first_turn.history(self.page), {"old"})
        self.assertFalse(await self.probe.pin(self.page, self.scope))
        await self.page.evaluate("""() => {
            document.querySelector('main').dataset.chatState='new';
            document.querySelector('.conversation-item').append(document.querySelector('textarea'));
        }""")
        self.assertFalse(await self.probe.pin(self.page, self.scope))

    async def test_loading_title_cannot_count_as_an_old_conversation(self):
        await self.page.set_content("""<main><h1 class=chat-title>标题生成中…</h1>
            <textarea aria-label="问题"></textarea></main>""")
        before, initial = await self.observe()
        self.assertTrue(before.loading)
        await self.page.locator("h1").evaluate("el => el.textContent='新对话'")
        after, final = await self.observe()
        flags, allowed = transition._evidence(before, after, vision.compare(initial, final), stable=True)
        self.assertNotIn("title_reset", flags)
        self.assertFalse(allowed)

    async def test_real_message_cleared_while_preview_stays_visible(self):
        await self.page.set_content("""<nav><span data-message-role=user>历史提问</span></nav>
          <main><h1 class=chat-title>新对话</h1><div data-role=assistant>当前对话</div>
          <textarea aria-label="问题"></textarea></main>""")
        before, initial = await self.observe()
        self.assertTrue(before.messages)
        await self.page.locator("main div").evaluate("el => el.remove()")
        after, final = await self.observe()
        evidence, safe = transition._evidence(before, after, vision.compare(initial, final), stable=True)
        self.assertIn("messages_cleared", evidence)
        self.assertTrue(safe)

    async def test_history_does_not_block_first_turn_but_new_live_messages_do(self):
        await self.page.set_content("""<div role=navigation><span data-role=assistant>历史</span></div>
          <div data-testid=conversation-list><span class=user-message>历史</span></div>
          <div data-testid=chat-item data-role=user>历史</div>
          <div class=conversation-item><span data-author=user>历史</span></div>
          <main data-chat-state=new><h1 class=chat-title>新对话</h1>
          <div data-nasus-mask><span data-role=user>遮罩</span></div>
          <div aria-hidden=true><span data-role=assistant>隐藏</span></div>
          <textarea aria-label="问题"></textarea></main>""")
        self.assertEqual(await self.page.locator(sessions._MESSAGES).count(), 6)
        self.assertTrue(await self.probe.pin(self.page, self.scope))
        await sessions.verify_before_send(self.page, self.scope)
        for role in ("user", "assistant"):
            with self.subTest(role=role):
                await self.page.evaluate("""role => {
                    const node = document.createElement("div");
                    node.dataset.role = role;
                    node.textContent = "当前消息";
                    document.querySelector("main").append(node);
                }""", role)
                with self.assertRaisesRegex(runner._Unavailable, "会话已出现消息"):
                    await sessions.verify_before_send(self.page, self.scope)
                await self.page.locator("main > div[data-role]").evaluate("el => el.remove()")
