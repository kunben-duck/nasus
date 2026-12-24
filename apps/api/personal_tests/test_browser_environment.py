"""Browser checks are local, reversible and independent of sign-in."""
from contextlib import asynccontextmanager
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from fastapi.testclient import TestClient

from apps.api.app.personal import browser_discovery as discovery, browser_environment as settings
from apps.api.app.personal import browser_runtime as runtime, cycle_login
from apps.api.app.personal.storage import Conflict, Workspace


class BrowserProbeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, NASUS_PERSONAL_CHROMIUM=""))
        self.page = Mock(url="about:blank", goto=AsyncMock())
        self.page.is_closed.return_value = False
        self.context = SimpleNamespace(new_page=AsyncMock(return_value=self.page), close=AsyncMock())
        self.browser = SimpleNamespace(version="150.0", new_context=AsyncMock(return_value=self.context),
                                       close=AsyncMock())
        self.launch = AsyncMock(return_value=self.browser)

        @asynccontextmanager
        async def fake_driver():
            yield SimpleNamespace(chromium=SimpleNamespace(launch=self.launch))

        self.enterContext(patch("playwright.async_api.async_playwright", fake_driver))

    async def test_probe_uses_one_blank_page_and_releases_resources(self):
        result = await settings.probe("")
        self.assertTrue(result["ok"])
        self.assertEqual([r["stage"] for r in result["rows"]], ["driver", "launch", "context", "page"])
        self.assertFalse(self.launch.call_args.kwargs["headless"])
        self.page.goto.assert_not_awaited()
        self.context.close.assert_awaited_once()
        self.browser.close.assert_awaited_once()

    async def test_path_precedes_driver_and_explicit_override_cannot_silently_fall_back(self):
        with patch.dict(sys.modules, {"playwright.async_api": None}):
            invalid = await settings.probe("relative")
            missing = await settings.probe("")
        self.assertEqual(invalid["rows"][-1]["code"], "invalid_path")
        self.assertEqual(missing["rows"][-1]["code"], "missing_driver")
        self.assertIn("npm run dev:personal", missing["rows"][-1]["suggestion"])
        with patch.dict(os.environ, NASUS_PERSONAL_CHROMIUM="not an executable"):
            self.assertFalse((await settings.probe(""))["ok"])
            self.launch.assert_not_awaited()
            with patch.object(discovery, "validate", return_value="chosen"):
                self.assertTrue((await settings.probe("manual"))["ok"])
            self.assertEqual(self.launch.call_args.kwargs["executable_path"], "chosen")

    async def test_manual_launch_failure_never_switches_to_a_different_browser(self):
        self.launch.side_effect = PermissionError("sensitive")
        with patch.object(discovery, "validate", return_value="chosen"):
            result = await settings.probe("manual")
        self.launch.assert_awaited_once()
        self.assertFalse(result["ok"])
        self.assertEqual(result["rows"][-1]["code"], "permission_denied")
        self.assertNotIn("sensitive", str(result))

    async def test_automatic_fallback_after_context_failure(self):
        first = SimpleNamespace(new_context=AsyncMock(side_effect=TimeoutError()), close=AsyncMock())
        self.launch.side_effect = [first, self.browser]
        with patch.object(runtime, "_options", return_value=[("Chrome", {}), ("Edge", {})]):
            result = await settings.probe("")
        first.close.assert_awaited_once()
        self.assertTrue(result["ok"])
        self.assertIn("Edge", result["browser"])
        self.assertEqual([(r["stage"], r["code"]) for r in result["rows"] if not r["ok"]],
                         [("context", "timeout")])

    async def test_page_failure_releases_context_and_preserves_the_stage(self):
        self.context.new_page.side_effect = RuntimeError("private")
        with patch.object(runtime, "_options", return_value=[("Chrome", {})]):
            result = await settings.probe("")
        self.assertFalse(result["ok"])
        self.assertEqual(result["rows"][-1]["stage"], "page")
        self.assertNotIn("private", str(result))
        self.context.close.assert_awaited_once()
        self.browser.close.assert_awaited_once()

    async def test_failure_retry_and_actual_expiration_are_separate(self):
        manager = cycle_login.LoginManager()
        key = ("project", "https://example.invalid")
        with patch.object(runtime, "_options", return_value=[("Chrome", {})]):
            self.launch.side_effect = RuntimeError("Missing X server private")
            first = await manager._command(key, "open", "/", "", "")
            await manager._windows[key].opener
        result = await manager._command(key, "status", "/", "", "")
        self.assertEqual((result["state"], result["stage"], result["code"]), ("failed", "launch", "desktop"))
        self.assertTrue(result["suggestion"])
        self.assertNotIn("private", str(result))
        self.launch.side_effect = None
        retry = await manager._command(key, "open", "/", "", "")
        await manager._windows[key].opener
        self.assertNotEqual(first["login_id"], retry["login_id"])
        with self.assertRaises(Conflict):
            await manager._command(key, "confirm", "/", first["login_id"], "")
        self.assertEqual(manager._windows[key].state, "pending")
        manager._windows[key]._disconnected(self.page)
        await manager._windows[key].closed.wait()
        expired = manager._windows[key].view()
        self.assertEqual(expired["state"], "expired")
        self.assertNotIn("stage", expired)

    async def test_navigation_failure_does_not_replay_business_request_or_expose_redirect(self):
        for message, code in (("ERR_CERT_AUTHORITY_INVALID", "certificate"), ("ERR_NAME_NOT_RESOLVED", "dns"),
                              ("ERR_PROXY_CONNECTION_FAILED", "proxy"), ("ERR_TIMED_OUT", "timeout")):
            with self.subTest(code=code):
                window = cycle_login._Window("https://example.invalid")
                self.page.goto.side_effect = RuntimeError(f"net::{message} https://private/callback?ticket=secret")
                self.page.goto.reset_mock()
                await window.open("/")
                self.page.goto.assert_awaited_once()
                status = window.view()
                self.assertEqual((status["state"], status["stage"], status["code"]), ("failed", "navigation", code))
                self.assertTrue(status["suggestion"])
                self.assertNotIn("private", str(status))
                self.assertNotIn("secret", str(status))
                self.assertIsNone(window.page)


class BrowserApiTests(unittest.TestCase):
    prefix = "/local/v1/browser/"

    def setUp(self):
        from apps.api.app.personal.api import create_app
        self.home = Path(self.enterContext(TemporaryDirectory()))
        self.ws = Workspace(self.home)
        (self.home / "personal.html").write_text("__PERSONAL_SESSION__")
        for folder in ("assets", "fonts"):
            (self.home / folder).mkdir()
        origin = "http://127.0.0.1:17658"
        self.client = TestClient(create_app(self.ws, self.home, origin), base_url=origin)
        self.addCleanup(self.client.close)
        self.client.headers["X-Personal-Session"] = self.client.get("/").text
        self.enterContext(patch.dict(os.environ, NASUS_PERSONAL_CHROMIUM=""))

    def test_only_the_local_session_can_read_choose_or_check(self):
        for path in ("environment", "choose", "check"):
            method = self.client.get if path == "environment" else self.client.post
            for headers in ({"Origin": "https://other.invalid"}, {"X-Personal-Session": "invalid"}):
                self.assertEqual(method(self.prefix + path, headers=headers).status_code, 403)
        response = self.client.post(self.prefix + "check", json=dict(path="", revision=0, url="https://other.invalid"))
        self.assertEqual(response.status_code, 422)

    def test_bad_override_and_picker_errors_are_sanitized(self):
        with patch.dict(os.environ, NASUS_PERSONAL_CHROMIUM="https://private/?token=private"):
            self.assertNotIn("private", self.client.get(self.prefix + "environment").text)
        with patch.object(discovery, "choose", return_value=""):
            self.assertEqual(self.client.post(self.prefix + "choose", json={}).json(), {"path": ""})
        with patch.object(discovery, "choose", side_effect=RuntimeError("private")):
            error = self.client.post(self.prefix + "choose", json={})
            self.assertEqual(error.status_code, 409)
            self.assertNotIn("private", error.text)

    def test_only_successful_explicit_save_changes_workspace_preference(self):
        def check(path, revision, save=True):
            return self.client.post(self.prefix + "check", json=dict(path=path, save=save, revision=revision))

        with (patch.object(settings, "probe", side_effect=lambda _: dict(ok=True, saved=False)) as probe,
              patch.object(discovery, "validate", return_value="normalized")):
            self.assertFalse(check("chosen", 0, False).json()["saved"])
            self.assertEqual(settings.preference(self.ws), ("", 0))
            self.assertTrue(check("chosen", 0).json()["saved"])
            self.assertEqual(settings.preference(Workspace(self.home)), ("normalized", 1))
            self.assertEqual(check("", 0).status_code, 409)
            self.assertEqual(probe.await_count, 2)
        self.assertFalse(check("invalid", 1).json()["saved"])
        self.assertEqual(settings.preference(self.ws), ("normalized", 1))
        with patch.object(settings, "probe", return_value=dict(ok=True, saved=False)):
            self.assertTrue(check("", 1).json()["saved"])
        self.assertEqual(settings.preference(self.ws), ("", 2))

    def test_delayed_save_cannot_overwrite_a_concurrent_change(self):
        async def delayed(_):
            settings._save(self.ws, "other", 0)
            return dict(ok=True, saved=False)

        with patch.object(settings, "probe", delayed):
            result = self.client.post(self.prefix + "check", json=dict(path="", save=True, revision=0))
        self.assertEqual(result.status_code, 409)
        self.assertEqual(settings.preference(self.ws), ("other", 1))
