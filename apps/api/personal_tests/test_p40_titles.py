"""P40. Dynamic assertion targets are observations, never model-written expectations."""
import os
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from apps.api.app.personal import (cycle_dynamic as dynamic, cycle_environment as sessions,
                                   cycle_ui_agent as agent, cycle_ui_decision, cycle_ui_runner as runner,
                                   cycle_ui_titles as titles)
from apps.api.personal_tests.test_p32_goals import step


@unittest.skipUnless(os.environ.get("NASUS_PERSONAL_CHROMIUM"), "Requires local Chromium.")
class DynamicTitles(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.page, self.scope = await self.enterAsyncContext(
            runner.isolated_page("http://127.0.0.1:8264", True, lambda: False, None))
        await self.page.route("**/*", lambda route: route.fulfill(body="<main></main>"))
        await self.page.goto("http://127.0.0.1:8264/#/home")
        self.scope.phase = "action"
        self.scope.environment = SimpleNamespace(mode="fresh", marker="private-identity",
                                                  initial_title=None, first_turn=None, absent_on_entry=True)
        self.state = self.scope.dynamic = dynamic.State()
        self.nav = self.scope.navigator = agent.Navigator(None, "stub", self.state.experience, lambda _: None)
        self.views = []

        def decide(ws, ref, view, **kwargs):
            self.views.append(view)
            return dict(action="locate_title", id=view["controls"][0]["id"])

        self.enterContext(patch.object(cycle_ui_decision, "decide", side_effect=decide))
        await self.page.set_content("""
            <title>private-application</title><header><h1>private-application</h1></header>
            <aside><button data-chat-id="old"><span>private-history 法国</span></button></aside>
            <main data-chat-id="private-identity"><h1>private-static 法国</h1>
            <section></section><footer><textarea aria-label="问题"></textarea></footer></main>""")
        capture = step("capture", "会话标题")
        self.state.begin(capture, [capture], {})
        await dynamic.perform(self.page, self.scope, capture)
        self.state.query = "private-question"
        self.scope.step = 5

    async def answer(self, heading="", current=""):
        await self.page.evaluate("""([heading, current]) => {
            document.querySelector('section').insertAdjacentHTML('beforebegin', heading);
            document.querySelector('aside').insertAdjacentHTML('afterbegin', current);
            document.querySelector('section').innerHTML='<div data-role=assistant>private-reply</div>';
        }""", [heading, current])
        self.state.turns = 1
        self.state.reply = "private-reply"
        self.state.chat_started = True
        self.state.action = "expect_changed"

    async def read(self):
        return await titles.read(self.page, self.scope, "会话标题")

    async def test_heading_is_selected_once_then_pinned_across_assertions(self):
        await self.answer('<h1 class="rand777"><span>法国首都</span></h1>')
        changed = step("expect_changed", "会话标题")
        self.assertTrue(dynamic.dynamic_title(self.scope, changed))
        self.assertIn("非空会话标题", await dynamic.perform(self.page, self.scope, changed))
        self.state.action = "title_contains"
        self.assertIn("关键词", await dynamic.perform(self.page, self.scope, step("expect_text", "会话标题", "法国")))
        self.assertEqual(len(self.views), 1)
        self.assertEqual(self.views[0]["goal"], "locate_title")
        self.assertIn("title_checked", self.nav.trace[0]["evidence"])
        self.assertEqual(self.nav.title_steps, [5])
        for fragment in ("private-", "法国", "rand777", "127.0.0.1"):
            self.assertNotIn(fragment, str((self.views, self.nav.trace, self.state)))
        await self.page.evaluate("document.querySelector('.rand777').textContent='错误主题'")
        with self.assertRaisesRegex(runner._Unavailable, "断言期间"):
            await self.read()

    async def test_new_nested_header_and_bound_current_row_can_agree(self):
        await self.answer('<header><span class="r543">新标题</span></header>',
                          '<button data-chat-id="private-identity" aria-current="page"><span>新标题</span></button>')
        self.assertEqual(await self.read(), "新标题")
        self.assertEqual([t["zone"] for t in self.views[0]["controls"]], ["main", "sidebar"])
        self.assertNotIn("新标题", str(self.views))

    async def test_header_can_wrap_one_title_among_unrelated_controls(self):
        await self.answer('<header><button><span>法国</span></button><div class="p4m5"><span>月球</span></div>'
                          '<a href="/"><strong>法国</strong></a></header>')
        self.assertEqual(await self.read(), "月球")
        self.state.action = "expect_length"
        self.assertIn("上限", await dynamic.perform(self.page, self.scope, step("expect_length", "会话标题", "2")))
        self.assertEqual(len(self.views), 1)

    async def test_exact_title_without_capture_records_pre_submit_state(self):
        self.state = self.scope.dynamic = dynamic.State()
        send = step("send", "", "private-question")
        exact = step("expect_title", "会话标题", "真实主题")
        self.state.begin(send, [send, exact], {})
        control = await self.page.query_selector("textarea")
        await control.evaluate("el => el.enterKeyHint = 'send'")
        with patch.object(self.nav, "pick", return_value=None):
            await dynamic._compose(self.page, control, self.scope, send.value, send.selector)
        self.assertIsNotNone(self.state.title_probe)
        await self.answer("<h1>真实主题</h1>")
        self.state.begin(exact, [send, exact], {})
        self.assertIn("完全一致", await dynamic.perform(self.page, self.scope, exact))
        self.assertNotIn("真实主题", str(self.views))

    async def test_recheck_and_stop_never_synthesize_a_result(self):
        await self.answer("<h2>会话标题</h2>")
        with patch.object(cycle_ui_decision, "decide", side_effect=[dict(action="recheck"), dict(action="stop")]):
            self.assertIsNone(await self.read())
            with self.assertRaisesRegex(runner._Unavailable, "未确认标题位置"):
                await self.read()
        self.assertEqual([r["outcome"] for r in self.nav.trace], ["observed", "stopped"])
        self.assertEqual(self.nav.title_steps, [])

    async def test_dynamic_candidate_cannot_rewrite_keyword_assertion(self):
        await self.answer('<h2>不相关内容</h2>')
        self.state.action = "title_contains"
        with patch.object(runner, "TITLE_SECONDS", 1.8), self.assertRaisesRegex(runner._AssertionMismatch, "未包含"):
            await dynamic.perform(self.page, self.scope, step("expect_text", "会话标题", "法国"))
        self.assertNotIn("法国", str(self.views))

    async def test_no_static_draft_message_page_history_or_welcome_can_authorize_a_match(self):
        await self.page.evaluate("""document.querySelector('main').insertAdjacentHTML('afterbegin',
            '<h1>private-before-submit</h1>')""")
        await titles.baseline(self.page, self.scope)
        await self.answer("""
            <div class="chat-welcome"><h1>欢迎，法国</h1></div>
            <div role="alert"><h1>法国</h1></div><h1>private-question</h1>
            <article><h1>法国</h1></article><div data-nasus-mask><h1>法国</h1></div>
            <h1>private-application</h1><div aria-live="polite"><h2>法国</h2></div>
            <h1 hidden>法国</h1><h2>private-reply</h2>""")
        await self.page.evaluate("""document.querySelector('[data-role=assistant]').innerHTML =
            '<h1 class="chat-title">法国</h1>'""")
        self.assertIsNone(await sessions._title(self.page))
        self.assertIsNone(await self.read())
        self.assertFalse(self.views)

    async def test_disagreeing_sources_do_not_offer_a_choice(self):
        await self.answer("<h1>完整主题</h1>",
                          '<button data-chat-id="private-identity" aria-current="page">不同主题</button>')
        with self.assertRaisesRegex(runner._Unavailable, "冲突"):
            await self.read()
        self.assertFalse(self.views)

    async def test_redraw_in_flight_invalidates_id_even_with_same_text(self):
        await self.answer("<h1 id=title2>会话主题</h1>")
        original = self.nav._request

        async def redraw(*args, **kwargs):
            choice = await original(*args, **kwargs)
            await self.page.evaluate("title2.replaceWith(title2.cloneNode(true))")
            return choice

        with patch.object(self.nav, "_request", side_effect=redraw):
            self.assertIsNone(await self.read())
        self.assertEqual(self.nav.trace[-1]["outcome"], "changed")
        self.assertEqual(await self.read(), "会话主题")
        self.assertNotEqual(*[v["controls"][0]["id"] for v in self.views])
        self.assertEqual(self.views[-1]["feedback"], "page_changed")

    async def test_legacy_title_and_immediate_contract_stay_local(self):
        await self.answer('<h1 aria-live="polite" data-testid="session-title">已有标记</h1>')
        self.assertEqual(await self.read(), "已有标记")
        self.assertFalse(self.views)
        self.state.immediate_topic = True
        self.assertFalse(dynamic.dynamic_title(self.scope, step("expect_changed", "会话标题")))
        self.state.immediate_topic = False
        self.scope.navigator = None
        self.assertFalse(dynamic.dynamic_title(self.scope, step("expect_changed", "会话标题")))

    async def test_session_change_before_read_invalidates_target(self):
        await self.answer("<h1>新标题</h1>")
        await self.page.evaluate("document.querySelector('main').dataset.chatId='other'")
        with self.assertRaisesRegex(runner._Unavailable, "活动会话"):
            await self.read()
        self.assertFalse(self.views)
