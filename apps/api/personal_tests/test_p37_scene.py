"""P37–P41. Validate the local scene, bounded decisions and evidence at review."""
from copy import deepcopy
import json
import os
import unittest

from apps.api.app.personal import (cycle_environment as sessions, cycle_ui_agent as agent,
                                   cycle_ui_decision as policy, cycle_ui_runner as runner)
from apps.api.personal_tests import test_p32_goals as base, test_p43_exweb as layouts


class Decisions(unittest.TestCase):
    def test_verdict_is_scoped_to_the_current_observation(self):
        text = '{"action":"confirm_fresh","id":""}'
        self.assertEqual(policy._choice(text, {("confirm_fresh", "")}), json.loads(text))
        for invalid in (set(), {("confirm_fresh", "s1")}, {("proceed", "")}):
            with self.assertRaises(policy.InvalidDecision):
                policy._choice(text, invalid)
        view = dict(goal="locate_title", choices=["confirm_fresh", "submit", "recheck", "stop"],
                    controls=[dict(id="t3", actions=["locate_title", "submit", "expand"],
                                   role="heading", label="当前标题", zone="main")])
        self.assertEqual(policy._request(view)[1], {("recheck", ""), ("stop", ""), ("locate_title", "t3")})

    def test_dynamic_decision_and_bound_id_are_both_required_at_review(self):
        case = dict(environment=dict(mode="fresh"), steps=[dict(action=a) for a in ("open", "send", "expect_changed")])
        trace = [dict(step=i, goal=g, action=a, outcome="selected") for i, g, a in (
            (1, "new", "new"), (1, "verify_new", "confirm_fresh"), (2, "composer", "composer"),
            (2, "submit", "submit"), (3, "locate_title", "locate_title"))]
        trace[1]["evidence"] = ["stable", "empty_surface", "empty_editor", "title_absent",
                                "new_invitation", "bound_id", "model_confirmed"]
        trace[4]["evidence"] = ["dynamic_title", "title_checked"]

        def valid(rows):
            return agent.covered(case, rows, provisional=True, title_steps=[3])

        self.assertTrue(valid(trace))
        self.assertFalse(valid(trace[:-1]))
        for i in [1, 4]:
            for key in set(trace[i]["evidence"]) - {"title_absent"}:
                partial = deepcopy(trace)
                partial[i]["evidence"].remove(key)
                self.assertFalse(valid(partial), key)


@unittest.skipUnless(os.environ.get("NASUS_PERSONAL_CHROMIUM"), "Requires local Chromium.")
class Observations(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = base.BrowserGoals.asyncSetUp
    prepare = base.BrowserGoals.prepare

    async def test_linked_question_starters_can_identify_a_start_page_without_a_new_button(self):
        await self.prepare("""<main><section><h2 id="lead">从灵感开始</h2>
            <button>从何入手？</button><button>今天发生了什么？</button></section>
            <textarea aria-label="问题" aria-describedby="lead"></textarea></main>""")
        self.assertEqual([r["action"] for r in self.nav.trace], ["ready"])
        self.assertEqual(self.views[-1]["state"]["fresh_basis"], "starters")
        self.assertIn("linked_starters", self.nav.trace[-1]["evidence"])
        self.assertNotIn("灵感", str(self.views))
        await self.page.evaluate("document.querySelector('section').remove()")
        await sessions.verify_before_send(self.page, self.scope)
        self.assertIn("pending_id", self.nav.trace[-1]["evidence"])
        await self.page.evaluate("document.querySelector('main').dataset.chatId='fresh'")
        await self.scope.environment.first_turn.confirm(self.page, self.scope)
        self.assertIn("bound_id", self.nav.trace[-1]["evidence"])

    async def test_active_id_or_floating_suggestions_cannot_establish_a_start_page(self):
        self.respond = lambda v: dict(action="stop", id="")
        for marker, style in [('data-chat-id="old"', ''), ('', 'position:fixed')]:
            with self.subTest(marker=marker), self.assertRaises(runner._Unavailable):
                await self.prepare(f"""<main {marker}><section style="{style}"><h2 id="lead">从灵感开始</h2>
                    <button>从何入手？</button><button>今天发生了什么？</button></section>
                    <textarea aria-label="问题" aria-describedby="lead"></textarea></main>""")
            self.assertNotIn("ready", self.views[-1]["choices"])

    async def test_structure_recheck_recovers_after_delayed_unfamiliar_prompt(self):
        request = self.nav._request

        def choose(view):
            if view["goal"] == "verify_new" and "survey" in view["choices"]:
                return dict(action="survey", id="")
            return layouts.choose(view)

        async def delayed(scope, view, **kwargs):
            choice = await request(scope, view, **kwargs)
            if choice["action"] == "survey":
                await self.page.evaluate("""() => {
                  document.querySelector('section').hidden=false;
                  document.querySelector('textarea').setAttribute('aria-describedby','lead')
                }""")
            return choice

        self.respond = choose
        self.nav._request = delayed
        await self.prepare("""<main><button onclick="window.n=(window.n||0)+1">新建对话</button>
            <section hidden><h2 id="lead">private-unfamiliar</h2>
            <button>private-example-A?</button><button>private-example-B?</button></section>
            <textarea aria-label="问题"></textarea></main>""")
        self.assertEqual(await self.page.evaluate("window.n"), 1)
        self.assertEqual([r["action"] for r in self.nav.trace], ["new", "survey", "confirm_fresh"])
        self.assertNotIn("private-", str(self.views))
        latest = self.views[-1]
        self.assertNotIn("survey", latest["choices"])
        self.assertTrue(latest["state"]["observations"]["unique_main"])
        self.assertEqual(latest["state"]["after"]["scene"]["invitation"], "linked_starters")
        self.assertEqual(latest["state"]["plan"]["objective"], "evaluate_reset")
        self.assertTrue({"replanned", "surveyed", "model_confirmed"} <= set(self.nav.trace[-1]["evidence"]))

    async def test_clearing_messages_with_visual_corroboration_needs_no_named_welcome(self):
        self.respond = layouts.choose
        await self.prepare("""<main><button onclick="document.querySelector('article').remove()">新建会话</button>
            <article data-role="user" style="height:180px;background:navy">private-old</article>
            <textarea aria-label="问题"></textarea></main>""")
        proof = self.nav.trace[-1]["evidence"]
        self.assertTrue({"messages_cleared", "surface_changed", "model_confirmed"} <= set(proof))
        self.assertNotIn("new_invitation", proof)

    async def test_prompt_in_toast_is_not_a_session_transition(self):
        self.respond = lambda v: dict(action="stop", id="") if v["goal"] == "verify_new" else layouts.choose(v)
        with self.assertRaisesRegex(runner._Unavailable, "独立会话切换证据"):
            await self.prepare("""<main><button onclick="toast.hidden=false">新建会话</button>
                <div id="toast" hidden role="status"><span>请提出问题</span></div>
                <textarea aria-label="问题"></textarea></main>""")
        self.assertFalse(set(self.views[-1]["choices"]) & {"proceed", "confirm_fresh"})

    async def test_ambiguous_log_after_preallocation_blocks_the_first_send(self):
        self.respond = layouts.choose
        await self.prepare("""<main><button onclick="this.parentElement.dataset.chatId='private-preassigned'">
            新建会话</button><div role="log"></div><textarea aria-label="问题"></textarea></main>""")
        self.assertIn("prebound_id", self.nav.trace[-1]["evidence"])
        self.assertNotIn("private-preassigned", str(self.views))
        await self.page.evaluate("""document.querySelector('[role=log]').innerText='private-previous'""")
        with self.assertRaisesRegex(runner._Unavailable, "会话记录区"):
            await sessions.verify_before_send(self.page, self.scope)

    async def test_editor_replacement_invalidates_confirmation_before_commit(self):
        request = self.nav._request
        self.respond = layouts.choose
        changed = False

        async def race(scope, view, **kwargs):
            nonlocal changed
            choice = await request(scope, view, **kwargs)
            if choice["action"] == "confirm_fresh" and not changed:
                await self.page.evaluate("""() => {
                  const e=document.querySelector("textarea"); e.replaceWith(e.cloneNode(true))
                }""")
                changed = True
            return choice

        self.nav._request = race
        await self.prepare("""<main><button onclick="window.n=(window.n||0)+1;intro.hidden=false">新建会话</button>
            <div hidden id="intro">请提出问题</div><textarea aria-label="问题"></textarea></main>""")
        self.assertEqual(await self.page.evaluate("window.n"), 1)
        self.assertEqual(self.views[-1]["feedback"], "fresh_state_changed")
        self.assertEqual([row["outcome"] for row in self.nav.trace], ["selected", "changed", "selected"])
