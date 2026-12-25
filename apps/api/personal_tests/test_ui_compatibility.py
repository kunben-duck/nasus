"""The operator can probe an existing model, independently of all task and browser grants."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
import httpx

from apps.api.app.personal import cycle_ui_gateway, model_ui_probe
from apps.api.app.personal.api import create_app
from apps.api.app.personal.storage import Conflict, Workspace
from apps.api.personal_tests.test_local_model_workspace import local, reply


def valid():
    return reply({"action": "recheck", "id": ""})


class UICompatibilityTests(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(TemporaryDirectory()))
        (home / "personal.html").write_text("__PERSONAL_SESSION__")
        for directory in ("assets", "fonts"):
            (home / directory).mkdir()
        self.ws = Workspace(home)
        self.transport = self.enterContext(patch.object(httpx.HTTPTransport, "handle_request"))
        self.transport.return_value = reply({"ok": True})
        self.identifier = self.ws.add_model(local())
        self.transport.reset_mock()
        url = "http://127.0.0.1:17658"
        self.client = TestClient(create_app(self.ws, home, url), base_url=url)
        self.addCleanup(self.client.close)
        self.client.headers["X-Personal-Session"] = self.client.get("/").text
        self.prefix = "/local/v1/models/"
        self.path = self.prefix + self.identifier + "/ui-compatibility"

    def profile(self):
        return self.client.get(self.prefix + "ui-compatibility").json()[self.identifier]

    def probe(self, *responses, image=False):
        self.transport.reset_mock()
        self.transport.side_effect = responses
        check = self.client.post(self.path, json=dict(confirm=True, image=image))
        self.assertEqual(check.status_code, 200)
        self.assertEqual(self.transport.call_count, len(responses))
        self.body = [json.loads(call.args[0].content) for call in self.transport.call_args_list]
        report = check.json()
        self.assertEqual(self.profile(), report["profile"])
        return report

    def test_opening_settings_only_reads_local_cache_and_check_needs_consent(self):
        self.assertEqual(set(self.profile().values()), {"unknown"})
        for command in ({}, {"confirm": "yes"}, {"confirm": True, "task": "private"},
                        {"confirm": True, "image_url": "private"}):
            self.assertEqual(self.client.post(self.path, json=command).status_code, 422)
        self.assertEqual(self.client.post(self.path, json={"confirm": False}).status_code, 409)
        self.assertEqual(self.client.post(self.prefix + "missing/ui-compatibility",
                                         json={"confirm": True}).status_code, 409)
        for headers in ({"Origin": "https://other.invalid"}, {"X-Personal-Session": "expired"}):
            self.assertEqual(self.client.post(self.path, headers=headers, json={"confirm": True}).status_code, 403)
        self.transport.assert_not_called()

    def test_json_success_only_one_check_no_image_or_tool_grant_and_cache_expires(self):
        report = self.probe(valid())
        self.assertEqual(report["profile"], dict(json_mode="accepted", preferred="json_mode",
                                                  image="unknown", plain="unknown"))
        self.assertEqual(report["results"][0]["feature"], "json_mode")
        self.assertNotIn("image_url", str(self.body))
        self.assertNotIn("_expected", str(self.body))
        self.assertEqual(self.body[0]["response_format"], {"type": "json_object"})
        self.assertFalse(self.body[0]["stream"])
        self.assertEqual(self.client.get("/local/v1/model-roles").json()["capabilities"], {})
        with patch.object(cycle_ui_gateway, "monotonic", return_value=cycle_ui_gateway.monotonic() + 901):
            self.assertEqual(set(self.profile().values()), {"unknown"})

    def test_invalid_json_decision_checks_plain_mode_and_has_separate_probe_logs(self):
        for content in ({}, {"action": "stop", "id": ""}, ""):
            result = self.probe(reply(content), valid())
            self.assertEqual([item["status"] for item in result["results"]], ["unstable", "accepted"])
            self.assertNotIn("response_format", self.body[1])
            self.assertEqual(result["profile"]["preferred"], "plain")
        calls = self.ws.model_logs.list(source="probe", model_id=self.identifier)["items"]
        self.assertEqual(len(calls), 6)
        self.assertEqual({row["role"] for row in calls}, {"controller"})
        self.assertEqual(calls[0]["status"], "success")
        self.assertTrue(all("UI 兼容性自检" in row["label"] and not row["task_id"] for row in calls))

    def test_optional_synthetic_image_rejection_preserves_plain_success(self):
        error = dict(error_code="InferHub.001001020.406", error_msg="The request model is not multimodal")
        report = self.probe(
            httpx.Response(400, json={"error": dict(code="unsupported_parameter", param="response_format")}),
            valid(), httpx.Response(200, json=dict(error, error=error, text="[DONE]")), image=True)
        self.assertEqual(report["profile"], dict(json_mode="rejected", plain="accepted",
                                                  preferred="plain", image="rejected"))
        self.assertNotIn("image_url", str(self.body[:2]))
        self.assertNotIn("response_format", self.body[-1])
        data = self.body[-1]["messages"][-1]["content"][1]["image_url"]["url"]
        self.assertTrue(data.startswith("data:image/png;base64,"))
        self.assertNotIn("base64", str(report))
        self.assertEqual(self.probe(valid(), valid(), image=True)["profile"]["image"], "accepted")

    def test_no_inference_on_ambiguous_replies_or_rejected_tools_or_unknown_transport(self):
        for response in (httpx.ReadTimeout("private"), httpx.Response(429), httpx.Response(503),
                         reply({"script": "private"}), httpx.Response(200, json={"choices": []})):
            report = self.probe(response, image=True)
            self.assertEqual(report["results"][0]["status"], "unknown")
            self.assertNotIn("private", str(report))
        result = self.probe(reply({}), reply({}), image=True)
        self.assertEqual([row["status"] for row in result["results"]], ["unstable"] * 2)
        self.assertEqual(result["profile"]["preferred"], "unknown")

    def test_same_model_cannot_be_probed_twice_at_once(self):
        service = model_ui_probe.UICompatibility(self.ws)
        request = model_ui_probe.Probe(confirm=True)
        entered, leave = Event(), Event()

        def wait(_):
            entered.set()
            leave.wait(5)
            return valid()

        self.transport.side_effect = wait
        with ThreadPoolExecutor(max_workers=1) as executor:
            first = executor.submit(service.check, self.identifier, request)
            try:
                self.assertTrue(entered.wait(5))
                with self.assertRaises(Conflict):
                    service.check(self.identifier, request)
            finally:
                leave.set()
            self.assertEqual(first.result()["profile"]["preferred"], "json_mode")
        self.transport.assert_called_once()
