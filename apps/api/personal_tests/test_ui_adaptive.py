"""Exercise real UI decision validation. Browser fixtures serve only synthetic content."""
import json
import os
from types import SimpleNamespace
import unittest

import httpx

from apps.api.app.personal import (cycle_dynamic, cycle_environment as sessions, cycle_execution,
    cycle_ui_agent as agent, cycle_ui_decision as ui, cycle_ui_runner as runner, cycle_ui_transition, provider)
from apps.api.personal_tests import test_p26_decision as base, test_p32_goals as steps
from apps.api.personal_tests.test_p42_gateway import Fixture, NO_FORMAT, OK, PNG


class Adaptive(Fixture, unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        super().setUp()
        self.events = []
        self.scope = SimpleNamespace(step=1, check=lambda: None)
        self.nav = agent.Navigator(self.ws, "c", None, self.events.append)

    def bodies(self):
        return [json.loads(call.args[0].content) for call in self.transport.call_args_list]

    async def request(self, response, **kwargs):
        self.transport.side_effect = [response]
        return await self.nav._request(self.scope, self.view, **kwargs)

    async def test_truncated_echo_and_malformed_text_switch_both_modes_without_replaying_input(self):
        def echo(request):
            text = json.loads(request.content)["messages"][1]["content"]
            pretty = json.dumps(json.loads(text), ensure_ascii=False)
            return httpx.Response(200, json=base.reply(pretty[:98], finish="length"))
        self.view["state"] = dict(loading=False, new_clicked=True)
        self.transport.side_effect = echo
        self.assertIsNone(await self.nav._request(self.scope, self.view))
        self.assertEqual(self.nav.trace[-1]["issue"], "echo")
        self.assertFalse(self.nav.expanded)
        self.assertTrue(self.nav.plain)
        self.view["feedback"] = "invalid_choice"
        self.assertEqual((await self.request(httpx.Response(200, json=OK)))["action"], "proceed")
        a, b = self.bodies()
        self.assertNotIn("response_format", b)
        self.assertIn("复述", b["messages"][0]["content"])
        self.assertEqual(b["max_tokens"], 256)
        self.assertFalse(b["stream"])
        self.assertNotIn(a["messages"][1]["content"], b["messages"][0]["content"])
        self.assertTrue(agent.Navigator(self.ws, "c", None, print).plain)
        self.assertFalse(agent.Navigator(self.ws, "a", None, print).plain)
        self.assertIsNone(await self.request(httpx.Response(200, json=base.reply(b["messages"][1]["content"]))))
        self.assertFalse(self.nav.plain)
        self.assertEqual(self.nav.trace[-1]["next_mode"], "json_mode")
        self.assertEqual((await self.request(httpx.Response(200, json=OK)))["action"], "proceed")
        self.assertIn("response_format", self.bodies()[-1])

    async def test_stale_control_then_empty_object_can_still_switch_mode(self):
        self.assertIsNone(await self.request(httpx.Response(200, json=base.reply(dict(action="proceed", id="stale")))))
        self.assertFalse(self.nav.plain)
        self.assertIsNone(await self.request(httpx.Response(200, json=base.reply({}))))
        self.assertTrue(self.nav.plain)
        self.assertIn("控件", self.bodies()[-1]["messages"][0]["content"])

    async def test_parallel_rejection_beats_in_flight_result_and_preexisting_navigator(self):
        cache = ui.capabilities(self.ws, "c")
        old = cache.revision()
        self.nav = agent.Navigator(self.ws, "c", None, self.events.append, vision=True)
        cache.record("image", "rejected")
        cache.record("json_mode", "rejected")
        cache.success(False, True, old)
        with self.assertRaises(ui.ImageRejected):
            await self.nav._request(self.scope, self.view, diagram=PNG, evidence=[])
        self.assertFalse(self.nav.trace)
        self.transport.assert_not_called()
        self.assertTrue(self.nav.local_only)
        await self.request(httpx.Response(200, json=OK))
        self.assertNotIn("response_format", self.bodies()[0])
        self.assertEqual(cache.snapshot(full=True)["preferred"], "plain")

    def test_plain_only_controller_can_be_added_only_after_explicit_rejection(self):
        model = provider.ModelConfig(name="plain", model="local", url="https://gateway.invalid/v1")
        self.transport.side_effect = [httpx.Response(400, json=dict(error=NO_FORMAT)),
                                      httpx.Response(200, json=base.reply(dict(ok=True)))]
        provider.test_connection(model, "example")
        self.assertEqual(["response_format" in b for b in self.bodies()], [True, False])
        self.transport.reset_mock()
        self.transport.side_effect = [httpx.Response(200, json=base.reply({}))]
        with self.assertRaises(provider.ModelError):
            provider.test_connection(model, "example")
        self.transport.assert_called_once()

    async def test_explicit_format_rejection_never_bounces_back_to_json(self):
        self.transport.side_effect = [httpx.Response(400, json={"error": NO_FORMAT}),
                                      httpx.Response(200, json=base.reply({}))]
        self.assertIsNone(await self.nav._request(self.scope, self.view))
        self.assertTrue(self.nav.plain)
        self.assertNotIn("next_mode", self.nav.trace[-1])
        self.assertEqual(ui.capabilities(self.ws, "c").snapshot()["json_mode"], "rejected")
        result = await self.request(httpx.Response(200, json=base.reply('```json\n{"action":"proceed","id":""}\n```')))
        self.assertEqual(result, {"action": "proceed", "id": ""})
        self.assertNotIn("response_format", self.bodies()[-1])

    async def test_invalid_feedback_stays_in_its_node_and_has_no_original_prose(self):
        context = dict(id="cycle", project_id="project", runs=[dict(id="run")])
        for k, text in enumerate([{"": "private-reason"}, {}, ""]):
            self.nav = agent.Navigator(self.ws, "c", None, self.events.append)
            node = (f"worker{k}", "browser", "浏览器")
            with cycle_execution.model_scope(self.ws, context, node, source="ui"):
                self.assertIsNone(await self.request(httpx.Response(200, json=base.reply(text))))
                self.assertEqual((await self.request(httpx.Response(200, json=OK)))["action"], "proceed")
            rows = self.ws.model_logs.list(source="ui", task_id="cycle", activity_id=node[0])["items"]
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[1]["error_code"], "empty" if not isinstance(text, dict) else "invalid_decision")
            self.assertIn("纠错", rows[0]["label"])
            self.assertEqual({r["role"] for r in rows}, {"controller"})
            self.assertNotIn("private-reason", str(self.nav.trace) + str(self.events) + str(self.bodies()[-1]))

    async def test_bad_visual_answers_fall_back_for_this_case_only(self):
        self.nav = agent.Navigator(self.ws, "c", None, self.events.append, screenshot=True, visual_id="a")
        for _ in range(2):
            self.assertIsNone(await self.request(httpx.Response(200, json=base.reply({})), screenshot=PNG, evidence=[]))
        self.assertFalse(self.nav.screenshot)
        self.assertTrue(self.nav.local_only)
        self.assertEqual(ui.capabilities(self.ws, "a").snapshot()["image"], "unknown")
        await self.request(httpx.Response(200, json=OK), evidence=[])
        self.assertEqual(self.bodies()[-1]["model"], "pinned")
        self.assertIsInstance(self.bodies()[-1]["messages"][-1]["content"], str)
        self.assertTrue(self.nav.trace[-1]["correcting"])
        self.assertTrue(agent.Navigator(self.ws, "c", None, print, screenshot=True, visual_id="a").screenshot)

    async def test_visual_and_controller_are_independent(self):
        self.nav = agent.Navigator(self.ws, "c", None, self.events.append, screenshot=True, visual_id="a")
        self.assertIsNone(await self.request(httpx.Response(200, json=base.reply({})), screenshot=PNG, evidence=[]))
        self.assertTrue(self.nav.visual_plain)
        self.assertFalse(self.nav.plain)
        await self.request(httpx.Response(200, json=OK), screenshot=PNG, evidence=[])
        await self.request(httpx.Response(200, json=OK))
        self.assertEqual([row["json_mode"] for row in self.nav.trace], [True, False, True])
        self.assertEqual([b["model"] for b in self.bodies()], ["other", "other", "pinned"])
        self.assertNotIn("image_url", str(self.bodies()[-1]))
        self.assertFalse(self.nav.trace[-1].get("correcting"))

    async def test_unknown_prefix_and_tool_proposals_cannot_trigger_correction(self):
        for value, finish in [('{"goal":"verify_new","target":"","script":"private', "length"),
                              ('{"action":"proceed","id":"","tool_calls":["private"]}', "stop")]:
            with self.assertRaises(runner._Unavailable):
                await self.request(httpx.Response(200, json=base.reply(value, finish=finish)))
            self.assertFalse(self.nav.plain)
            self.assertFalse(self.nav.trace[-1].get("local_review"))
        self.assertEqual(self.transport.call_count, 2)


@unittest.skipUnless(os.environ.get("NASUS_PERSONAL_CHROMIUM"), "Requires local Chromium.")
class Browser(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        fixture = base.ControllerDecision()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.http = fixture.http
        self.events = []
        self.views = []
        self.origin = "http://127.0.0.1:8264"
        self.page, self.scope = await self.enterAsyncContext(
            runner.isolated_page(self.origin, True, lambda: False, None))
        await self.page.route("**/*", lambda route: route.fulfill(body="<main></main>"))
        await self.page.goto(self.origin + "/#/home")
        self.scope.dynamic = cycle_dynamic.State()
        self.scope.phase = "prepare"
        self.nav = self.scope.navigator = agent.Navigator(fixture.ws, "c", self.scope.dynamic.experience,
                                                          self.events.append)
        self.case = dict(environment=dict(mode="fresh", instance="AC-001"), auto_ui=True,
                         _instances=sessions.Instances(), _navigator=self.nav)

    async def prepare(self, change):
        await self.page.set_content(f"""<main><button onclick="n++;{change}">新建会话</button>
            <h1 class=chat-title id=h>原会话</h1><textarea aria-label="消息"></textarea></main>
            <script>window.n=0</script>""")
        plan = [steps.step("open"), steps.step("capture", "会话标题"), steps.step("send")]
        await runner._prepare(self.page, self.scope, plan, self.case, steps.snapshot)

    async def test_two_invalid_outputs_trigger_only_local_reads_then_live_verification(self):
        def decide(url, key, body):
            view = json.loads(body["messages"][1]["content"])
            self.views.append(view)
            if view["goal"] == "new":
                button = next(c for c in view["controls"] if "new" in c["actions"])
                return base.reply(dict(action="new", id=button["id"]))
            if len(self.views) < 4:
                return base.reply({})
            return base.reply(dict(action="proceed", id=""))
        self.http.side_effect = decide
        await self.prepare("h.textContent='新对话'")
        self.assertEqual([r.get("local_review") for r in self.nav.trace], [None, "recheck", "recheck", None])
        self.assertEqual([r["outcome"] for r in self.nav.trace], ["selected","rejected","rejected","selected"])
        self.assertEqual([r["json_mode"] for r in self.nav.trace], [True, True, False, False])
        self.assertEqual(self.views[-1]["state"]["remaining_checks"]["recheck"], 0)
        self.assertTrue(any("本机只读复查" in text for text in self.events))
        self.assertEqual(await self.page.evaluate("n"), 1)
        self.assertEqual(await self.page.locator("textarea").input_value(), "")

    async def test_no_progress_cannot_unlock_a_send_or_duplicate_click(self):
        def decide(url, key, body):
            view = json.loads(body["messages"][1]["content"])
            if view["goal"] == "new":
                button = next(c for c in view["controls"] if "new" in c["actions"])
                return base.reply(dict(action="new", id=button["id"]))
            self.views.append(view)
            self.assertNotIn("proceed", view["choices"])
            return base.reply({})
        self.http.side_effect = decide
        with self.assertRaisesRegex(runner._Unavailable, "纠错已达上限"):
            await self.prepare("")
        self.assertEqual(await self.page.evaluate("n"), 1)
        self.assertIsNotNone(self.views[-1]["state"]["observations"])
        self.assertEqual(self.nav.trace[-2]["local_review"], "survey")
        self.assertFalse(any(r["goal"] == "verify_new" and r["outcome"] == "selected" for r in self.nav.trace))

    async def test_identity_probe_can_only_extend_read_window_on_empty_object(self):
        self.http.return_value = base.reply({})
        self.assertEqual(await cycle_ui_transition.extend_identity_check(self.page, self.scope), 3)
        self.assertEqual(self.nav.trace[-1]["local_review"], "identity")
        self.assertEqual(self.nav.trace[-1]["outcome"], "rejected")
        self.http.assert_called_once()
