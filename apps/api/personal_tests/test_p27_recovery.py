"""Exercise only synthetic UI with Chromium. The model boundary returns explicit test choices."""
import os
import unittest
from unittest.mock import patch

from apps.api.app.personal import (cycle_experience, cycle_ui_agent as agent,
                                   cycle_ui_decision, cycle_ui_runner as runner, cycle_ui_sight)


class Evidence(unittest.TestCase):
    def test_no_pass_on_missing_misplaced_or_rejected_decisions(self):
        case = dict(environment={"mode": "fresh"},
                    steps=[dict(action=a) for a in ("open", "click", "click", "send", "expect_reply")])
        rows = [dict(step=i, goal=g, action=g, outcome="selected") for i, g in
                [(1, "new"), (2, "agent"), (3, "option"), (4, "composer"), (4, "submit")]]
        self.assertTrue(agent.covered(case, rows))
        self.assertFalse(agent.covered(case, None))
        for index in range(len(rows)):
            for bad in [dict(step=5), dict(outcome="changed"), dict(action="stop")]:
                with self.subTest(index=index, change=bad):
                    alters = list(rows)
                    alters[index] = dict(rows[index], **bad)
                    self.assertFalse(agent.covered(case, alters))
        rows[0].update(action="ready")
        rows[-1].update(action="enter")
        self.assertTrue(agent.covered(case, rows))
        self.assertFalse(agent.covered(dict(case, environment={"mode": "existing"}), rows))
        self.assertFalse(agent.covered(dict(steps=[dict(action="open")]), rows))

    def test_memory_accepts_only_a_unique_current_target_and_valid_routes(self):
        memory = cycle_experience.Experience()
        frame, digest = "1" * 64, "a" * 64
        memory.learn_target(frame, "private")
        memory.learn_route("new", frame, ["submit", "new"])
        self.assertFalse(memory._observed)
        memory.learn_target(frame, digest)
        self.assertFalse(memory.suggested_target(frame, {"x": digest}))
        memory._verified = memory._observed.copy()
        self.assertEqual(memory.suggested_target(frame, {"x": digest}), "x")
        self.assertFalse(memory.suggested_target(frame, {"x": digest, "y": digest}))
        self.assertFalse(memory.suggested_target(frame, {"x": frame}))
        self.assertFalse(memory.suggested_target(digest, {"x": digest}))


@unittest.skipUnless(os.environ.get("NASUS_PERSONAL_CHROMIUM"), "Requires local Chromium.")
class Recovery(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        origin = "http://127.0.0.1"
        self.page, self.scope = await self.enterAsyncContext(runner.isolated_page(origin, True, lambda: False, None))
        await self.page.route(origin + "/", lambda route: route.fulfill(body="<main></main>"))
        await self.page.goto(origin + "/#/home")
        self.nav = agent.Navigator(None, "controller", cycle_experience.Experience(), lambda _: None)
        self.decide = self.enterContext(patch.object(cycle_ui_decision, "decide"))
        self.observations = []

    def policy(self, *choices):
        plan = iter(choices)

        def decide(ws, ref, snapshot, *, usage):
            self.observations.append(snapshot)
            action, label = next(plan)
            if not label:
                return dict(action=action, id="")
            control, = [c for c in snapshot["controls"] if label in c["label"] and action in c["actions"]]
            return dict(action=action, id=control["id"])
        self.decide.side_effect = decide

    def change_after_first_response(self, javascript):
        request = self.nav._request

        async def change(scope, observation):
            decision = await request(scope, observation)
            if len(self.nav.trace) == 1:
                await self.page.evaluate(javascript)
            return decision
        self.nav._request = change

    async def test_redrawn_button_is_discarded_and_only_replacement_is_clicked(self):
        await self.page.set_content('<button id="original">查询</button><script>window.clicked=[];'
                                    'document.onclick=e=>clicked.push(e.target.id)</script>')
        self.policy(("click", "查询"), ("click", "查询"))
        self.change_after_first_response("""() => {
            const fresh=original.cloneNode(true); fresh.id='fresh'; original.replaceWith(fresh);
        }""")
        chosen = await self.nav.pick(self.page, self.scope, "click", "查询")
        await chosen.click()
        self.assertEqual(await self.page.evaluate("clicked"), ["fresh"])
        self.assertEqual([r["outcome"] for r in self.nav.trace], ["changed", "selected"])
        self.assertEqual(self.observations[1]["feedback"], "page_changed")

    async def test_model_directs_two_different_menus_and_then_hover(self):
        await self.page.set_content("""
            <header>
             <button aria-haspopup=menu id=t onclick="events.push('themes')">外观偏好</button>
             <button aria-haspopup=menu id=c onmouseenter="events.push('chat'); next.hidden=false">会话管理</button>
            </header>
            <aside><button hidden id=next>新建会话</button></aside>
            <script>window.events=[]</script>""")
        self.policy(("expand", "外观"), ("hover", "会话"), ("new", "新建"))
        button = await self.nav.pick(self.page, self.scope, "new")
        self.assertEqual(await button.get_attribute("id"), "next")
        self.assertEqual(await self.page.evaluate("events"), ["themes", "chat"])
        self.assertEqual([v["feedback"] for v in self.observations], ["", "observe_after_expand", "observe_after_hover"])
        self.assertEqual(self.observations[-1]["recent"], ["expand", "hover"])

    async def test_cannot_discard_draft_during_exploration(self):
        await self.page.set_content('<header><button aria-haspopup=menu onclick="this.remove()">会话管理</button>'
                                    '</header><input type=text value="private-draft">')
        self.policy(("expand", "会话"))
        with self.assertRaisesRegex(runner._Unavailable, "草稿"):
            await self.nav.pick(self.page, self.scope, "new")
        self.assertEqual(await self.page.locator("button").count(), 1)
        self.assertNotIn("private-draft", str(self.observations))

    async def test_unrelated_editors_and_form_submit_are_not_used(self):
        await self.page.set_content("""
            <textarea role=searchbox></textarea><aside><textarea></textarea></aside>
            <form id=chat><textarea data-testid=chat-input>private-body</textarea><button>发送</button></form>
            <button role=tab>发送</button>
            <form id=other><button>发送</button></form>""")
        items = await cycle_ui_sight.observe(self.page, self.scope, "composer")
        candidate, = [c for c in items if "composer" in c.actions]
        editor = await candidate.locator.element_handle()
        self.assertEqual(await editor.get_attribute("data-testid"), "chat-input")
        self.scope.composing = "private-body"
        self.policy(("submit", "发送"))
        button = await self.nav.pick(self.page, self.scope, "submit", editor=editor)
        await self.nav.validate_submit(self.page, self.scope, button, editor)
        self.assertEqual(await button.evaluate("el => el.form.id"), "chat")
        await button.evaluate("el => el.setAttribute('form', 'other')")
        with self.assertRaisesRegex(runner._Unavailable, "目标|表单"):
            await self.nav.validate_submit(self.page, self.scope, button, editor)
        self.assertNotIn("private-body", str(self.observations))

    async def test_enter_permission_lost_during_request_is_not_reused(self):
        await self.page.set_content('<textarea id=q enterkeyhint=send>sample</textarea>')
        editor = await self.page.locator("textarea").element_handle()
        self.scope.composing = "sample"
        self.policy(("enter", ""), ("stop", ""))
        self.change_after_first_response("q.removeAttribute('enterkeyhint')")
        with self.assertRaisesRegex(runner._Unavailable, "停止"):
            await self.nav.pick(self.page, self.scope, "submit", editor=editor, enter=True)
        self.assertNotIn("enter", self.observations[1]["choices"])
        self.assertEqual(self.nav.trace[0]["outcome"], "changed")

    async def test_auto_submit_during_model_request_is_never_replayed(self):
        await self.page.set_content('<textarea id=q>test</textarea><button>发送</button>')
        editor = await self.page.locator("textarea").element_handle()
        self.scope.composing = "test"
        self.policy(("submit", "发送"))
        self.change_after_first_response("""async () => {
            await fetch("/", {method: "POST", body: q.value});
        }""")
        with self.assertRaisesRegex(runner._Unavailable, "未重复发送"):
            await self.nav.pick(self.page, self.scope, "submit", editor=editor)
        self.assertEqual(self.scope.write_count, 1)
        self.assertEqual(len(self.nav.trace), 1)

    async def test_budget_prevents_another_provider_request(self):
        self.nav.trace = [{}] * agent.MAX_CALLS
        with self.assertRaisesRegex(runner._Unavailable, "次数"):
            await self.nav.pick(self.page, self.scope, "inspect")
        self.decide.assert_not_called()
