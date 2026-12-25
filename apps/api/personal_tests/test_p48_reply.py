"""Unfamiliar editor and reply markup, with all browser requests fulfilled in memory."""
from contextlib import asynccontextmanager
import os
import unittest
from unittest.mock import patch

from apps.api.app.personal import (cycle_dynamic as dynamic, cycle_reply_surface as surface,
                                   cycle_targets as targets, cycle_ui_runner as runner)


@unittest.skipUnless(os.environ.get("NASUS_PERSONAL_CHROMIUM"), "Requires local Chromium.")
class ReplyEvidence(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from playwright.async_api import async_playwright

        pw = await self.enterAsyncContext(async_playwright())
        browser = await runner._launch(pw)
        self.addAsyncCleanup(browser.close)
        self.page = await browser.new_page()
        self.origin = "https://example.test"
        await self.page.route("**/*", lambda route: route.fulfill(content_type="text/html", body="<main></main>"))
        await self.page.goto(self.origin)
        self.scope = runner._Traffic(self.origin, True, lambda: False)
        self.scope.dynamic = dynamic.State()
        await self.enterAsyncContext(self.scope.observe(self.page))

    @asynccontextmanager
    async def submission(self):
        prior = await surface.before_send(self.page)
        try:
            yield dict(before=prior, message="介绍春天")
        finally:
            await prior.dispose()

    async def test_body_level_replies_for_three_turns_with_editor_in_main(self):
        # The desktop verification page appends assistant replies beside main.
        sent = []

        async def respond(route):
            sent.append(route.request.post_data)
            await route.fulfill(content_type="text/plain; charset=utf-8", body="已收到" + sent[-1])

        await self.page.route("**/message", respond)
        await self.page.set_content("""<main data-conversation-id="local-chat">
            <input type=file aria-label="附件"><textarea aria-label="问题"></textarea><button>发送</button>
          </main>
          <script>
            document.querySelector('button').onclick = async () => {
                const input = document.querySelector('textarea');
                const result = await fetch('/message', {method:'POST', body:input.value});
                const reply = document.createElement('div');
                reply.dataset.role = 'assistant';
                reply.textContent = await result.text();
                document.body.append(reply);
                input.value = '';
            };
          </script>""")
        prompts = ["你好", "查一下四季度回款计划", "按月列出"]
        with patch.object(runner, "REPLY_SECONDS", 4):
            for turn, prompt in enumerate(prompts, 1):
                control = await targets._control(await dynamic.resolve(self.page, "send", "问题"))
                await dynamic._send(self.page, control, self.scope, prompt, "问题")
                self.assertEqual(self.scope.dynamic.reply, "已收到" + prompt)
                self.assertEqual(await dynamic._latest(self.page), (turn, "已收到" + prompt))
        self.assertEqual(sent, prompts)

    async def test_body_level_messages_do_not_expand_to_notifications_or_other_chats(self):
        for fragment in [
            '<div data-role=assistant role=status>保存成功</div>',
            '<div data-role=assistant style="position:fixed">通知</div>',
            '<div data-role=assistant>发送失败</div>',
            '<aside><div data-role=assistant>上一轮</div></aside>',
            '<main><div data-role=assistant>另一个会话</div></main>',
            '<div data-role=assistant>旧回答</div>',
            '<div class=reply>页面上的其他回复</div>',
        ]:
            with self.subTest(fragment=fragment):
                await self.page.set_content('<main><textarea></textarea></main><div data-role=assistant>旧回答</div>')
                async with self.submission() as proof:
                    await self.page.evaluate("html => document.body.insertAdjacentHTML('beforeend', html)", fragment)
                    self.assertFalse((await dynamic._latest(self.page, **proof))[1])

    async def test_unfamiliar_editor_and_exact_user_echo_before_new_stream(self):
        await self.page.set_content("""<aside><article data-role=assistant>历史</article></aside>
          <main>
            <div contenteditable=true role=textbox aria-label="向工作区留言" id=editor></div>
            <button id=send>发送</button>
          </main>
          <script>
          window.sent=0;
          send.onclick=()=>{
            window.sent++;
            const pane=document.querySelector("main");
            pane.insertAdjacentHTML("beforeend",
              "<x-item><span>你说</span><p>"+editor.innerText+"</p></x-item>"+
              "<x-item><section aria-live=polite aria-busy=true><p>先出现的片段</p></section></x-item>");
            editor.textContent="";
            editor.hidden=true;
            setTimeout(()=>{
              const area=pane.querySelector("section");
              area.removeAttribute("aria-busy");
              area.textContent="花开时节。";
            },900);
          };
          </script>""")
        self.assertFalse(await surface.has_messages(self.page))
        target = await dynamic.resolve(self.page, "send", "")
        with patch.object(runner, "REPLY_SECONDS", 4):
            await dynamic._send(self.page, await targets._control(target), self.scope, "介绍春天")
        self.assertEqual(await self.page.evaluate("window.sent"), 1)
        self.assertEqual(self.scope.dynamic.reply, "花开时节。")
        self.assertNotIn("花开时节", repr(self.scope.dynamic))

    async def test_speaker_label_has_to_be_separate_from_the_body(self):
        async with self.submission() as proof:
            await self.page.locator("main").evaluate("""el => el.innerHTML=
                '<x-item>介绍春天</x-item><y-item>助手说<z-item><p>花开时节。</p></z-item></y-item>'""")
            self.assertTrue(await surface.has_messages(self.page, explicit=True))
            self.assertEqual(await dynamic._latest(self.page, **proof), (1, "花开时节。"))

    async def test_empty_live_regions_and_history_do_not_block_new_chat(self):
        await self.page.set_content("""<aside><p data-role=user>旧问题</p></aside>
            <main><textarea></textarea><div aria-live=polite aria-busy=false></div>
            <div role=status aria-live=polite aria-busy=false>配置就绪</div></main>""")
        self.assertFalse(await surface.has_messages(self.page))
        await self.page.locator("main").evaluate("""el=>el.insertAdjacentHTML('beforeend',
            '<article data-role=user>实际的上轮问题</article>')""")
        self.assertTrue(await surface.has_messages(self.page))

    async def test_remounted_history_is_not_a_new_reply(self):
        await self.page.set_content('<main><p data-role=assistant>旧答复</p></main>')
        async with self.submission() as proof:
            await self.page.locator("main").evaluate("""el=>el.innerHTML+=el.innerHTML""")
            self.assertFalse((await dynamic._latest(self.page, **proof))[1])

    async def test_wrong_speaker_history_and_transient_content_are_not_replies(self):
        for fragment in [
            '<p data-role=assistant>介绍春天</p>', '<p data-role=assistant>你说：介绍春天</p>',
            '<p data-role=assistant>网络错误，请稍后重试</p>', '<p data-role=assistant>生成中...</p>',
            '<p data-role=assistant>你说<br>介绍春天</p>', '<p data-role=assistant>抱歉，出了点问题。</p>',
            '<x-item>介绍春天</x-item><p aria-live=polite aria-busy=false>消息已发送</p>',
            '<p data-role=assistant>助手说</p>', '<div role=alert><p data-role=assistant>故障</p></div>',
            '<x-item>介绍春天</x-item><p role=status aria-live=polite aria-busy=false>已保存</p>',
            '<div data-role=user><p data-role=assistant>回显</p></div>',
            '<p aria-live=polite aria-busy=false>后台任务完成</p>',
            '<x-item>另一个问题</x-item><p aria-live=polite aria-busy=false>另一轮的答复</p>',
            '<aside><p data-role=assistant>历史</p></aside>',
            '<p data-role=assistant data-nasus-mask>敏感内容</p>',
        ]:
            with self.subTest(fragment=fragment):
                await self.page.set_content('<main><textarea></textarea><p data-role=assistant hidden>旧答复</p></main>')
                async with self.submission() as proof:
                    await self.page.locator("main").evaluate("""(el, html) => {
                        el.querySelector('p').hidden=false; el.insertAdjacentHTML('beforeend',html);
                    }""", fragment)
                    self.assertFalse((await dynamic._latest(self.page, **proof))[1])
