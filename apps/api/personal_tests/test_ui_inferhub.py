"""Only an explicitly refused UI image may switch the next observation to local mode."""
import json
from types import SimpleNamespace
import unittest

import httpx

from apps.api.app.personal import cycle_ui_agent as agent, cycle_ui_decision as ui
from apps.api.personal_tests.test_p42_gateway import Fixture, OK, PNG


REASON = dict(error_code="InferHub.001001020.406", error_msg="The request model is not multimodal")
ERROR = dict(REASON, error=REASON, text="[DONE]")
SSE_ERROR = "data: " + json.dumps(ERROR) + "\r\n\r\n"
SSE_TOKEN = 'data: {"choices":[{"delta":{"content":"private"}}]}\n\n'


class InferHub(Fixture, unittest.TestCase):
    def check_response(self, response, *, rejected=True, image=True):
        self.transport.reset_mock()
        self.transport.side_effect = [response]
        with self.assertRaises(ui.Diagnostic) as failure:
            ui.decide(self.ws, "c", self.view, diagram=PNG if image else None)
        self.transport.assert_called_once()
        self.assertNotIn("private", str(failure.exception))
        self.assertEqual(isinstance(failure.exception, ui.ImageRejected), rejected)
        if rejected:
            self.assertEqual(failure.exception.status, response.status_code)
        self.assertEqual(ui.capabilities(self.ws, "c").snapshot()["image"], "rejected" if rejected else "unknown")

    def test_exact_rejection_with_nonstandard_fields(self):
        for status in (200, 400, 406, 415, 422):
            for body in (REASON, {"error": REASON}, ERROR):
                with self.subTest(status=status, fields=list(body)):
                    self.check_response(httpx.Response(status, json=body))

    def test_ambiguous_errors_and_text_only_calls_never_trigger_fallback(self):
        for status in (200, 400, 406):
            self.check_response(httpx.Response(status, json=ERROR), rejected=False, image=False)
            for changes in (dict(error_msg="private"), dict(error_code="private"), dict(usage={}),
                            dict(choices=[]), dict(text="private"), dict(error=dict(REASON, output="private"))):
                with self.subTest(status=status, fields=list(changes)):
                    self.check_response(httpx.Response(status, json=ERROR | changes), rejected=False)
            duplicate = '{"error_msg":"private",' + json.dumps(REASON)[1:]
            self.check_response(httpx.Response(status, text=duplicate), rejected=False)
        for status in (401, 429, 503):
            self.check_response(httpx.Response(status, json=ERROR), rejected=False)

    def test_single_rejection_frame_including_mislabelled_split_stream(self):
        for stream in (SSE_ERROR, "event: error\r\n" + SSE_ERROR + "data: [DONE]\r\n\r\n"):
            wire = (": ping\r\n\r\n" + stream).encode()
            for status in (200, 400, 406):
                self.check_response(httpx.Response(status, content=iter((wire[:2], wire[2:24], wire[24:])),
                                                   headers={"Content-Type": "application/json"}))

    def test_rejection_mixed_with_generation_or_interruption_is_ambiguous(self):
        def incomplete():
            yield SSE_ERROR.encode()
            raise httpx.ReadTimeout("private")

        for stream in ((SSE_TOKEN + SSE_ERROR).encode(), (SSE_ERROR + SSE_TOKEN).encode(),
                       ("event: error\ndata: " + json.dumps(OK) + "\n\n").encode(), incomplete()):
            self.check_response(httpx.Response(200, content=stream), rejected=False)


class UiFallback(Fixture, unittest.IsolatedAsyncioTestCase):
    async def test_reobserve_without_image_and_cache_for_same_model_only(self):
        events = []
        scope = SimpleNamespace(step=1, check=lambda: None)
        self.view["state"] = dict(identity="absent", visual=dict(available=True))
        nav = agent.Navigator(self.ws, "c", None, events.append, vision=True)
        self.transport.side_effect = [httpx.Response(200, json=ERROR), httpx.Response(200, json=OK)]
        with self.assertRaises(ui.ImageRejected):
            await nav._request(scope, self.view, diagram=PNG, evidence=["stable"])
        self.transport.assert_called_once()
        self.assertEqual(nav.trace[0]["error_code"], "image_rejected")
        self.assertFalse(nav.vision)
        self.assertTrue(agent.Navigator(self.ws, "c", None, events.append, vision=True).local_only)
        self.assertTrue(agent.Navigator(self.ws, "a", None, events.append, vision=True).vision)
        # A fresh observation from the transition owner, never a transport replay.
        result = await nav._request(scope, self.view | {"feedback": "image_rejected_use_local"}, evidence=["stable"])
        self.assertEqual(result["action"], "proceed")
        self.assertEqual(nav.trace[-1]["vision"], "local")
        self.assertEqual(self.transport.call_count, 2)
        content = json.loads(self.transport.call_args.args[0].content)["messages"][-1]["content"]
        self.assertIsInstance(content, str)
        self.assertNotIn("image_url", content)
