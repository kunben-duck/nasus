"""Verify the first-turn boundary without submitting any data to an external system."""
import os
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from apps.api.app.personal import (browser_runtime, cycle_dynamic, cycle_environment as sessions,
                                   cycle_first_turn, cycle_ui_runner as runner)


def step(action, selector=""):
    return SimpleNamespace(action=action, selector=selector)


class IsolatedStartup(unittest.IsolatedAsyncioTestCase):
    async def test_retry_once_only_before_opening_a_page(self):
        closed = browser_runtime.Failure("launch", "closed", "closed", "")
        ready = browser_runtime.Opened("test", object(), object())
        with patch.object(browser_runtime, "launch", side_effect=[closed, ready]) as launch:
            self.assertIs(await runner._launch(None, "chosen", stack=object()), ready.page)
            self.assertEqual(launch.await_count, 2)
            self.assertEqual(*launch.await_args_list)
        for stage, code in (("launch", "closed"), ("launch", "permission_denied"), ("navigation", "closed")):
            with patch.object(browser_runtime, "launch",
                              side_effect=browser_runtime.Failure(stage, code, "blocked", "")) as launch:
                with self.assertRaises(browser_runtime.Failure):
                    await runner._launch(None)
                self.assertEqual(launch.await_count, 2 if (stage, code) == ("launch", "closed") else 1)


class ProvisionalPlan(unittest.TestCase):
    def test_deferred_binding_is_specific_to_first_questions(self):
        direct = [step("open"), step("capture", "会话标题"), step("send")]
        ask = [step("click", "Agent"), step("click", "知识问答")]
        self.assertTrue(sessions._first_question(direct))
        self.assertTrue(sessions._first_question([direct[0], *ask, *direct[1:]]))
        for extra in ([step("click", "删除")], [step("upload")], [step("send")],
                      [step("fill")], [step("click", "其他"), *ask]):
            self.assertFalse(sessions._first_question([direct[0], *extra, *direct[1:]]))


@unittest.skipUnless(os.environ.get("NASUS_PERSONAL_CHROMIUM"), "Requires local Chromium.")
class BlankSurface(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.page, self.scope = await self.enterAsyncContext(runner.isolated_page(
            "http://127.0.0.1", True, lambda: False, None))
        # Use a disposable document without navigating to a live service.
        await self.page.route("http://127.0.0.1/", lambda route: route.fulfill(body="<main>Test</main>"))
        await self.page.goto("http://127.0.0.1/#/home")
        self.scope.dynamic = cycle_dynamic.State()
        self.events = []
        case = dict(environment=dict(instance="AC-001", mode="fresh"), auto_ui=True,
                    _instances=sessions.Instances(), _prepare_event=self.events.append)
        self.env = self.scope.environment = sessions.Environment(case, [step("open"), step("send")], True)
        self.probe = cycle_first_turn.FirstTurn(self.env)

    async def render(self, attr='data-chat-state="new"', extra=""):
        await self.page.set_content(f"""<main {attr}><h1 class=chat-title>新对话</h1>
            <textarea aria-label="问题"></textarea>{extra}</main>""")

    async def test_reject_draft_history_ambiguous_and_generic_home(self):
        await self.render(attr="")
        self.assertFalse(await self.probe.pin(self.page, self.scope))
        for extra in ('<div data-role=user>old</div>', '<textarea aria-label="问题"></textarea>',
                      '<script>document.querySelector("textarea").value="private-draft"</script>',
                      '<input type=password>', '<div data-chat-state=active>active</div>'):
            with self.subTest(extra=extra):
                await self.render(extra=extra)
                self.assertFalse(await self.probe.pin(self.page, self.scope))
        await self.render('data-chat-state=new data-chat-id="private:unknown"')
        with self.assertRaisesRegex(runner._Unavailable, "标识"):
            await self.probe.pin(self.page, self.scope)
        self.assertFalse(self.events)

    async def test_explicit_new_page_with_preallocated_id_binds_before_send(self):
        await self.render('data-chat-state=new data-chat-id="private-new"')
        self.assertTrue(await self.probe.pin(self.page, self.scope))
        self.assertFalse(self.env.first_turn)
        self.assertEqual(self.env.instances.lookup(self.scope.url, "AC-001"), "private-new")
        self.assertNotIn("private-new", str(self.events))

    async def test_url_identity_must_be_new_and_cannot_be_reused_by_a_sibling(self):
        await self.render(attr="", extra='<aside><a href="#/chat/old">历史</a></aside>')
        await self.page.evaluate("location.hash='/chat/new'")
        self.assertTrue(await self.probe.pin(self.page, self.scope))
        with self.assertRaises(runner._Unavailable):
            self.env.instances.lookup(self.scope.url, "AC-001")
        await self.page.evaluate("location.hash='/chat/old'")
        with self.assertRaisesRegex(runner._Unavailable, "历史"):
            await self.probe.observe(self.page, self.scope)
        self.env.instances.bind(self.scope.url, "AC-002", "shared")
        await self.page.evaluate("location.hash='/chat/shared'")
        with self.assertRaisesRegex(runner._Unavailable, "重复"):
            await self.probe.confirm(self.page, self.scope)
        with self.assertRaises(runner._Unavailable):
            self.env.instances.lookup(self.scope.url, "AC-001")
