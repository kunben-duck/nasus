"""P32–P34. Replan from observations without retrying business operations."""
import os
import unittest
from unittest.mock import patch

from apps.api.app.personal import (cycle_dynamic, cycle_environment as sessions, cycle_ui, cycle_ui_agent as agent,
                                   cycle_ui_decision, cycle_ui_goals, cycle_ui_runner as runner,
                                   cycle_ui_vision)
from apps.api.personal_tests import test_p31_exweb as original


def step(action, selector="", value=""):
    return cycle_ui.Intent(method="UI", action=action, auto=True, path="/#/home" if action == "open" else "",
                           source_step=0 if action == "open" else 1, selector=selector, value=value)


async def snapshot(*_args):
    pass


class RecoveryGoals(unittest.TestCase):
    def test_same_observation_does_not_reopen_exhausted_alternatives(self):
        loop = cycle_ui_goals.Recovery()
        for action in ("recheck", "wait", "visual"):
            self.assertIn(action, loop.choices(False, True))
            loop.record(action, "replanned")
        self.assertEqual(loop.choices(False, True), ["stop", "recheck", "wait"])
        for action in ("recheck", "wait"):
            loop.record(action, "replanned")
        self.assertEqual(loop.choices(False, True), ["stop"])
        self.assertEqual(loop.choices(True, False), ["stop", "proceed"])

    def test_provisional_result_requires_real_binding_and_independent_evidence(self):
        evidence = {"stable", "bound_id", "empty_surface", "empty_editor"}
        self.assertFalse(cycle_ui_goals.complete(evidence | {"fresh_id"}, True))
        self.assertFalse(cycle_ui_goals.complete(evidence | {"stale_id", "composer_reset"}, True))
        self.assertFalse(cycle_ui_goals.complete(evidence | {"welcome", "pending_id"}, True))
        self.assertTrue(cycle_ui_goals.complete(evidence | {"welcome", "title_absent"}, True))
        self.assertFalse(cycle_ui_goals.complete(evidence | {"title_absent"}, True))
        self.assertTrue(cycle_ui_goals.complete(evidence | {"fresh_id"}, False))
        fresh = {"stable", "empty_surface", "fresh_id"}
        self.assertFalse(cycle_ui_goals.complete(fresh, False))
        self.assertTrue(cycle_ui_goals.complete(fresh | {"prebound_id"}, False))

    def test_menu_permission_remains_limited_to_a_reviewed_first_turn(self):
        for target, allowed in (("其他菜单", True), ("删除", False), ("其他", False), ("清空菜单", False)):
            plan = [step("open"), step("click", target), step("send")]
            self.assertFalse(sessions._first_question(plan))
            self.assertEqual(sessions._first_question(plan, menus=True), allowed)
            self.assertFalse(sessions._first_question(plan + [step("send")], menus=True))


@unittest.skipUnless(os.environ.get("NASUS_PERSONAL_CHROMIUM"), "Requires local Chromium.")
class BrowserGoals(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.origin = "http://127.0.0.1:8264"
        self.page, self.scope = await self.enterAsyncContext(
            runner.isolated_page(self.origin, True, lambda: False, None))
        await self.page.route("**/*", lambda route: route.fulfill(body="<main></main>"))
        await self.page.goto(self.origin + "/#/home")
        self.scope.dynamic = cycle_dynamic.State()
        self.scope.phase = "prepare"
        self.nav = self.scope.navigator = agent.Navigator(None, "stub", self.scope.dynamic.experience, lambda _: None)
        self.case = dict(environment=dict(mode="fresh", instance="AC-001"), auto_ui=True,
                         _instances=sessions.Instances(), _navigator=self.nav)
        self.views = []
        self.respond = original.choose

        def decide(ws, ref, view, **kwargs):
            self.views.append(view)
            return self.respond(view)

        self.enterContext(patch.object(cycle_ui_decision, "decide", side_effect=decide))

    async def prepare(self, html, extra=()):
        await self.page.set_content(html)
        plan = [step("open"), step("capture", "会话标题"), *extra, step("send")]
        return await runner._prepare(self.page, self.scope, plan, self.case, snapshot)

    async def test_a_persistent_chat_route_vetoes_old_or_contradictory_dom_markers(self):
        await self.page.evaluate("location.hash='/chat/old'")
        await self.page.set_content('<main data-chat-id="new">会话</main>')
        self.assertEqual(await sessions._active(self.page, strict=True), "old")
        await self.page.evaluate("document.querySelector('main').dataset.chatId='another'")
        with self.assertRaisesRegex(runner._Unavailable, "路由冲突"):
            await sessions._active(self.page, strict=True)

    async def test_initial_welcome_needs_no_click_then_title_must_appear(self):
        await self.prepare('<main><div class=chat-welcome>欢迎</div><textarea aria-label="消息"></textarea></main>')
        self.assertEqual([r["action"] for r in self.nav.trace], ["ready"])
        self.assertTrue(self.scope.environment.first_turn.title_absent)
        s = step("capture", "会话标题")
        self.scope.dynamic.begin(s, [s], self.case)
        self.assertIsNone(await runner._discover(self.page, s, self.scope, snapshot))
        self.assertIn("未展示标题", await cycle_dynamic.perform(self.page, self.scope, s))
        self.assertNotIn(s.selector, self.scope.dynamic.before)
        self.assertIn(s.selector, self.scope.dynamic.absent_titles)
        await self.page.evaluate("""document.querySelector('main').insertAdjacentHTML('afterbegin',
            '<h1 class="chat-title">提前出现的标题</h1>')""")
        with self.assertRaisesRegex(runner._Unavailable, "标题提前出现"):
            await sessions.verify_before_send(self.page, self.scope)

    async def test_initial_welcome_may_disappear_without_changing_the_editor_or_default_title(self):
        await self.prepare('<main><h1 class="chat-title">新对话</h1><div class=chat-welcome>欢迎</div>'
                           '<textarea aria-label="消息"></textarea></main>')
        self.assertEqual([r["action"] for r in self.nav.trace], ["ready"])
        await self.page.evaluate("document.querySelector('.chat-welcome').remove()")
        await sessions.verify_before_send(self.page, self.scope)
        case = dict(environment=dict(mode="fresh"), steps=[dict(action="open"), dict(action="send")])
        rows = self.nav.trace + [dict(step=2, goal=g, action=g, outcome="selected") for g in ("composer", "submit")]
        self.assertFalse(agent.covered(case, rows))
        await self.page.evaluate("document.querySelector('main').dataset.chatId='unique'")
        await self.scope.environment.first_turn.confirm(self.page, self.scope)
        self.assertTrue(agent.covered(case, rows))

    async def test_unknown_title_cannot_fulfil_an_explicit_empty_title_contract(self):
        self.case["environment"]["initial_title"] = ""
        self.respond = lambda v: dict(action="stop", id="") if v["goal"] == "verify_new" else original.choose(v)
        with self.assertRaisesRegex(runner._Unavailable, "缺少可核对的会话标题"):
            await self.prepare("""<main><button onclick="welcome.hidden=false">新建会话</button>
                <div id=welcome hidden class=chat-welcome>欢迎</div><textarea aria-label="消息"></textarea></main>""")
        self.assertNotIn("proceed", self.views[-1]["choices"])

    async def test_only_before_click_target_replacement_can_replan_discovery(self):
        capture = cycle_ui_vision.capture
        count = 0

        async def redraw(page, scope, **kwargs):
            nonlocal count
            count += 1
            if count == 1:
                await page.evaluate("create.replaceWith(create.cloneNode(true))")
            return await capture(page, scope, **kwargs)

        with patch.object(cycle_ui_vision, "capture", new=redraw):
            await self.prepare("""<main><button id=create onclick="n++;h.textContent='新对话'">新建会话</button>
                <h1 class=chat-title id=h>原会话</h1><textarea aria-label="消息"></textarea></main>
                <script>window.n=0</script>""")
        self.assertEqual(await self.page.evaluate("n"), 1)
        self.assertEqual([r["outcome"] for r in self.nav.trace], ["changed", "selected", "selected"])
        self.assertEqual(self.views[1]["feedback"], "page_changed")

    async def test_new_overlay_is_cleared_and_same_goal_resumes(self):
        await self.prepare("""<main><button onclick="n++;h.textContent='新对话';tour.hidden=false">新建会话</button>
            <h1 class=chat-title id=h>原会话</h1><textarea aria-label="消息"></textarea>
            <div id=tour role=dialog aria-label="新手引导" hidden><button onclick="tour.remove()">稍后再说</button></div>
            </main><script>window.n=0</script>""")
        self.assertEqual([r["action"] for r in self.nav.trace], ["new", "dismiss", "proceed"])
        self.assertEqual(await self.page.evaluate("n"), 1)
        self.assertIn("replanned", self.nav.trace[-1]["evidence"])

    async def test_recheck_missing_target_and_select_one_new_control(self):
        await self.page.set_content('<main><button hidden id=c>新建会话</button></main>')
        self.respond = lambda v: (dict(action="observe", id="") if not v["feedback"] else original.choose(v))
        await self.page.evaluate("setTimeout(() => c.hidden=false, 450)")
        chosen = await self.nav.pick(self.page, self.scope, "new")
        self.assertEqual(await chosen.get_attribute("id"), "c")
        self.assertEqual([v["state"]["plan"]["objective"] for v in self.views], ["locate_target", "select_target"])
        self.assertIn("replanned", self.nav.trace[-1]["evidence"])

    async def test_only_a_real_disclosure_control_can_be_explored_after_reset(self):
        for approved in (False, True):
            with self.subTest(approved=approved):
                self.nav.trace.clear()
                self.scope.phase = "prepare"
                item = step("click", "其他菜单")
                attrs = 'aria-haspopup="menu" aria-expanded="false"' if approved else ""
                await self.prepare(f"""<main><button onclick="h.textContent='新对话'">新建会话</button>
                  <h1 id=h class=chat-title>原会话</h1><button {attrs} onclick="n++">其他菜单</button>
                  <textarea aria-label="消息"></textarea></main><script>window.n=0</script>""", [item])
                self.scope.phase = "action"
                self.scope.dynamic.begin(item, [item], self.case)
                if approved:
                    await runner._drive(self.page, self.origin, item, None, self.scope, snapshot)
                else:
                    with self.assertRaisesRegex(runner._Unavailable, "展开菜单"):
                        await runner._drive(self.page, self.origin, item, None, self.scope, snapshot)
                self.assertEqual(await self.page.evaluate("n"), int(approved))
