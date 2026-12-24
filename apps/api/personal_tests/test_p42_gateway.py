"""Offline UI capability negotiation through the real adapter and a fake HTTP transport."""
from __future__ import annotations

import json
import socket
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import httpx

from apps.api.app.personal import (cycle_ui_agent as agent, cycle_ui_decision as ui, cycle_ui_gateway as gateway,
                                   cycle_ui_runner as runner, node_output, provider)
from apps.api.personal_tests import test_p26_decision as base


PNG = b"\x89PNG\r\n\x1a\n" + b"synthetic"
NO_IMAGE = dict(code="invalid_request_error", message="This model does not support image input.")
NO_FORMAT = dict(code="unsupported_parameter", param="response_format")
OK = base.reply(dict(action="proceed", id=""))


class Fixture:
    def setUp(self):
        fixture = base.ControllerDecision()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.ws = fixture.ws
        fixture.http.side_effect = provider.post_chat
        self.view = dict(goal="verify_new", target="", choices=["proceed", "stop"], controls=[],
                         recent=[], experience=[], state={}, feedback="")
        self.enterContext(patch.object(socket, "getaddrinfo", return_value=[
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.1", 443))]))
        self.transport = self.enterContext(patch.object(httpx.HTTPTransport, "handle_request"))


class Gateway(Fixture, unittest.TestCase):
    def ask(self, response, **opts):
        self.transport.reset_mock()
        self.transport.side_effect = [response]
        try:
            return ui.decide(self.ws, "c", self.view, **opts)
        finally:
            self.transport.assert_called_once()
            self.body = json.loads(self.transport.call_args.args[0].content)
            self.assertIs(self.body["stream"], False)

    def reject(self, response, expected, **opts):
        with self.assertRaises(ui.Diagnostic) as problem:
            self.ask(response, **opts)
        error = problem.exception
        self.assertIs(type(error), expected)
        self.assertNotIn("private", str(error))
        return error

    def capabilities(self):
        return ui.capabilities(self.ws, "c").snapshot()

    def test_generic_gateway_code_with_precise_image_error_uses_local_once(self):
        self.assertEqual(self.capabilities(), dict(image="unknown", json_mode="unknown"))
        self.transport.assert_not_called()
        for detail in (NO_IMAGE, dict(message="当前模型不支持图片输入。"),
                       dict(code=None, type="invalid_request_error", message="Image input is not supported."),
                       dict(code="unsupported_parameter", param="messages[1].content[1].image_url")):
            with self.subTest(detail=detail):
                failure = self.reject(httpx.Response(400, json={"error": detail}), ui.ImageRejected, screenshot=PNG)
                self.assertEqual((failure.code, failure.status, failure.unknown), ("image_rejected", 400, False))
                self.assertIn("HTTP 400", str(failure))
                self.assertEqual(self.capabilities(), dict(image="rejected", json_mode="unknown"))
        self.ask(httpx.Response(200, json=OK))
        self.assertEqual(self.capabilities(), dict(image="rejected", json_mode="accepted"))

    def test_bad_image_does_not_disable_another_case(self):
        for response in (httpx.Response(400, json={"error": dict(code="image_too_large")}),
                         httpx.Response(422, json={"error": dict(code="invalid_image_url")}),
                         httpx.Response(415)):
            self.reject(response, ui.ImageRejected, diagram=PNG)
            self.assertEqual(self.capabilities()["image"], "unknown")

    def test_never_treat_unrelated_unsupported_or_ambiguous_error_as_explicit_refusal(self):
        for response in (
            httpx.Response(400, json={"error": dict(code="invalid_request_error", message="private")}),
            httpx.Response(400, json={"error": dict(NO_IMAGE, message=NO_IMAGE["message"] + " private")}),
            httpx.Response(400, json={"error": dict(NO_IMAGE, code="invalid_api_key")}),
            httpx.Response(400, json={"error": dict(NO_IMAGE, param="response_format")}),
            httpx.Response(400, json={"error": dict(NO_IMAGE, usage={"total_tokens": 0})}),
            httpx.Response(415, json={"error": NO_IMAGE, "choices": []}),
            httpx.Response(400, json={"error": NO_FORMAT, "usage": {}}),
            httpx.Response(400, json={"error": NO_FORMAT, "data": {"usage": {}}}),
            httpx.Response(400, json={"error": dict(NO_FORMAT, code="invalid_request_error")}),
            httpx.Response(422, text='{"error":{"code":"unsupported_parameter","param":"response_format",'
                                    '"param":"response_format"}}'),
            httpx.Response(503, json={"error": NO_IMAGE}),
            httpx.Response(429, json={"error": NO_FORMAT}),
        ):
            with self.subTest(response=response):
                failure = self.reject(response, ui.Diagnostic, screenshot=PNG)
                self.assertEqual(failure.status, response.status_code)
                self.assertEqual(self.capabilities(), dict(image="unknown", json_mode="unknown"))
        self.reject(httpx.Response(400, json={"error": NO_IMAGE}), ui.Diagnostic)
        self.reject(httpx.Response(400, json={"error": NO_FORMAT}), ui.Diagnostic, plain=True)

    def test_unsupported_json_mode_retains_local_action_schema_in_nonstreaming_calls(self):
        self.reject(httpx.Response(400, json={"error": NO_FORMAT}), ui.FormatRejected)
        self.assertEqual(self.body["response_format"], {"type": "json_object"})
        self.assertEqual(self.capabilities()["json_mode"], "rejected")
        with patch.object(node_output, "wants_stream", return_value=True):
            self.assertEqual(self.ask(httpx.Response(200, json=OK), plain=True)["action"], "proceed")
            self.assertNotIn("response_format", self.body)
            with self.assertRaises(ui.InvalidDecision):
                self.ask(httpx.Response(200, json=base.reply(dict(action="new", id="c1"))), plain=True)
            self.reject(httpx.Response(200, json=base.reply("", refusal="private")), ui.Diagnostic, plain=True)
        self.assertEqual(self.capabilities()["json_mode"], "rejected")

    def test_confirmed_truncation_is_bounded_and_usage_is_visible(self):
        usage = []
        for content in ("", '{"action":"proce', '{"id":"","act', '{"action":"proceed","id":""}'):
            payload = base.reply(content, finish="length") | dict(usage=dict(total_tokens=1192))
            self.reject(httpx.Response(200, json=payload), ui.Truncated, usage=usage.append)
            self.assertEqual(self.body["max_tokens"], 256)
            error = self.reject(httpx.Response(200, json=payload), ui.Diagnostic, expanded=True, plain=True)
            self.assertEqual(error.code, "output_truncated")
            self.assertEqual(self.body["max_tokens"], 1024)
            self.assertNotIn("response_format", self.body)
        self.assertEqual(usage, [1192] * 4)

    def test_truncation_cannot_replay_unsafe_or_invalid_answers(self):
        for payload in (base.reply('{"action":"submit', finish="length"),
                        base.reply('{"script":"private', finish="length"),
                        base.reply('{"act ion":"proce', finish="length"),
                        base.reply("", finish="length", function_call=dict(name="private")),
                        base.reply("", finish="length", tool_calls=[dict(id="private")]),
                        base.reply("", finish="length", refusal="private"),
                        base.reply("", finish="length") | dict(error=dict(message="private")),
                        dict(choices=[]), base.reply(""), base.reply("", finish="content_filter")):
            self.reject(httpx.Response(200, json=payload), ui.Diagnostic, diagram=PNG)
            self.assertEqual(self.capabilities(), dict(image="unknown", json_mode="unknown"))

    def test_diagnostics_separate_transport_protocol_and_credentials_no_remote_text(self):
        for response, code, unknown in (
            (httpx.ConnectTimeout("private"), "connect", False),
            (httpx.ReadTimeout("private"), "read_timeout", True),
            (httpx.Response(200, text="private"), "transport", True),
            (httpx.Response(200, json={"error": NO_IMAGE}), "gateway_error", False),
            (httpx.Response(200, json={"choices": []}), "envelope", False),
            (httpx.Response(200, json=base.reply("", refusal="private")), "refusal", False),
            (httpx.Response(200, json=base.reply("")), "empty", False),
            (httpx.Response(400, json={"error": dict(param="max_tokens")}), "token_parameter", False),
            (httpx.Response(401, text="private"), "access", False),
            (httpx.Response(429, text="private"), "rate_limit", False),
            (httpx.Response(502, text="private"), "service", False),
        ):
            with self.subTest(code=code):
                failure = self.reject(response, ui.Diagnostic)
                self.assertEqual((failure.code, failure.unknown), (code, unknown))
                if unknown:
                    self.assertIn("结果未知", str(failure))

    def test_cache_never_confers_grants_and_expires_per_immutable_configuration(self):
        with patch.object(gateway, "monotonic", return_value=10):
            self.ask(httpx.Response(200, json=OK), screenshot=PNG)
            self.assertEqual(self.capabilities(), dict(image="accepted", json_mode="accepted"))
            self.ask(httpx.Response(200, json=OK))
            self.assertIsInstance(self.body["messages"][-1]["content"], str)
            for ws, identifier in ((self.ws, "a"), (None, "c"), (object(), "c")):
                self.assertEqual(ui.capabilities(ws, identifier).snapshot(), dict(image="unknown", json_mode="unknown"))
        with patch.object(gateway, "monotonic", return_value=911):
            self.assertEqual(self.capabilities(), dict(image="unknown", json_mode="unknown"))


class DecisionLoop(Fixture, unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        super().setUp()
        self.events = []
        self.scope = SimpleNamespace(step=1, check=lambda: None)
        self.nav = agent.Navigator(self.ws, "c", None, self.events.append, screenshot=True)
        self.view["state"] = dict(identity="absent", visual=dict(available=True))
        self.partial = base.reply('{"action":"proce', finish="length") | dict(usage=dict(total_tokens=257))

    def bodies(self):
        return [json.loads(call.args[0].content) for call in self.transport.call_args_list]

    async def test_each_adaptation_costs_one_request_and_does_not_repeat_the_browser_action(self):
        self.transport.side_effect = [
            httpx.Response(400, json={"error": NO_FORMAT}),
            httpx.Response(200, json=self.partial),
            httpx.Response(200, json=OK | dict(usage=dict(total_tokens=280))),
        ]
        result = await self.nav._request(self.scope, self.view)
        self.assertEqual(result, {"action": "proceed", "id": ""})
        self.assertEqual(len(self.nav.trace), 3)
        self.assertEqual([row["action"] for row in self.nav.trace], ["error", "error", "proceed"])
        self.assertEqual([row.get("error_code") for row in self.nav.trace], ["format_rejected", "output_truncated", None])
        self.assertEqual([row.get("tokens") for row in self.nav.trace], [None, 257, 280])
        self.assertEqual([row["outcome"] for row in self.nav.trace[:2]], ["adapted", "adapted"])
        self.assertEqual([row["json_mode"] for row in self.nav.trace], [True, False, False])
        self.assertEqual([row["output_limit"] for row in self.nav.trace], [256, 256, 1024])
        self.assertEqual([b["max_tokens"] for b in self.bodies()], [256, 256, 1024])
        self.assertEqual(["response_format" in b for b in self.bodies()], [True, False, False])
        self.assertTrue(all(b["stream"] is False for b in self.bodies()))
        later = agent.Navigator(self.ws, "c", None, self.events.append)
        self.assertTrue(later.plain)
        self.assertFalse(later.expanded)
        self.assertFalse(agent.Navigator(self.ws, "a", None, self.events.append).plain)

    async def test_last_call_does_not_reopen_the_budget(self):
        self.nav.trace = [dict(outcome="selected")] * (agent.MAX_CALLS - 1)
        self.transport.side_effect = [httpx.Response(200, json=self.partial)]
        with self.assertRaisesRegex(runner._Unavailable, "截断"):
            await self.nav._request(self.scope, self.view)
        self.assertEqual(len(self.nav.trace), agent.MAX_CALLS)
        self.assertEqual(self.nav.trace[-1]["tokens"], 257)
        self.transport.assert_called_once()

    async def test_repeated_truncation_stops_after_one_recovery(self):
        self.transport.side_effect = [httpx.Response(200, json=self.partial) for _ in range(2)]
        with self.assertRaisesRegex(runner._Unavailable, "扩容后仍被截断"):
            await self.nav._request(self.scope, self.view)
        self.assertEqual(self.transport.call_count, 2)
        self.assertEqual([row["tokens"] for row in self.nav.trace], [257, 257])
        self.assertEqual(self.nav.trace[-1]["error_code"], "output_truncated")

    async def test_cancellation_between_attempts_does_not_send_another_request(self):
        def deliver(_request):
            def cancel():
                raise InterruptedError("test stopped")
            self.scope.check = cancel
            return httpx.Response(200, json=self.partial)

        self.transport.side_effect = deliver
        with self.assertRaises(InterruptedError):
            await self.nav._request(self.scope, self.view)
        self.transport.assert_called_once()
        self.assertEqual(len(self.nav.trace), 1)

    async def test_unknown_or_ambiguous_status_does_not_initiate_any_retry(self):
        for response, code, fragment in (
            (httpx.ReadTimeout("private"), "read_timeout", "结果未知"),
            (httpx.Response(400, json={"error": {"message": "private"}}), "parameters", "HTTP 400"),
            (httpx.Response(429, json={"error": NO_FORMAT}), "rate_limit", "HTTP 429"),
            (httpx.Response(200, json=base.reply("", refusal="private")), "refusal", "拒绝回答"),
        ):
            with self.subTest(code=code):
                self.transport.reset_mock()
                self.transport.side_effect = [response]
                with self.assertRaisesRegex(runner._Unavailable, fragment):
                    await self.nav._request(self.scope, self.view, evidence=["stable"], screenshot=PNG)
                self.transport.assert_called_once()
                self.assertEqual(self.nav.trace[-1]["error_code"], code)
                self.assertIn(fragment, self.nav.trace[-1]["diagnostic"])
                self.assertNotIn("private", str(self.nav.trace) + str(self.events))
                self.assertNotIn("data:image", str(self.nav.trace))
                self.assertTrue(self.nav.screenshot)

    async def test_explicit_image_rejection_is_remembered_without_elevating_grants(self):
        self.transport.side_effect = [
            httpx.Response(400, json={"error": NO_IMAGE}),
            httpx.Response(200, json=OK),
        ]
        with self.assertRaises(ui.ImageRejected):
            await self.nav._request(self.scope, self.view, evidence=["stable"], screenshot=PNG)
        self.assertFalse(self.nav.screenshot)
        self.assertEqual(self.nav.trace[0]["vision"], "screenshot")
        self.assertEqual(self.nav.trace[0]["http_status"], 400)
        self.assertEqual(self.nav.trace[0]["error_code"], "image_rejected")
        # The transition owner will take a fresh local observation. A future
        # navigator can skip the rejected mode without sending a probe.
        next_case = agent.Navigator(self.ws, "c", None, self.events.append, screenshot=True)
        self.assertTrue(next_case.local_only)
        self.assertFalse(next_case.screenshot)
        await next_case._request(self.scope, self.view, evidence=["stable"])
        self.assertEqual(next_case.trace[0]["vision"], "local")
        self.assertEqual(self.transport.call_count, 2)
        self.assertIsInstance(self.bodies()[0]["messages"][-1]["content"], list)
        self.assertIsInstance(self.bodies()[1]["messages"][-1]["content"], str)
        self.assertFalse(agent.Navigator(self.ws, "c", None, self.events.append).screenshot)
