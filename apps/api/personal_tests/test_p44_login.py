"""P44–P46 login diagnostics, passive SSO and hand-back on disposable loopback pages."""
from http.server import ThreadingHTTPServer
import os
from threading import Thread
import unittest
from unittest.mock import patch

from apps.api.app.personal import cycle_login, cycle_login_ui as login_ui, cycle_quality, cycle_ui_runner as runner
from apps.api.app.personal.cycle_login_state import LoginRequired, diagnostic
from apps.api.personal_tests import test_cycle_login_ui as base


class PublicDiagnostics(unittest.TestCase):
    def test_only_known_codes_and_valid_fields_reach_the_report(self):
        private = "private-callback"
        for invalid in (private, [], {}, None):
            self.assertEqual(diagnostic(invalid, phase=invalid, status=True, step=False, write_uncertain=1,
                                        message=private, url=private), diagnostic())
        for status, step in ((600, 10001), (99, 0), ("401", "1")):
            self.assertEqual(diagnostic(status=status, step=step), diagnostic())
        raw = dict(code="request_denied", message=private, phase="open", step=1, status=401,
                   url=private, case_number=private, write_uncertain=False)
        run = dict(login_interruptions=[raw])
        result = dict(login_observations=[dict(code="sso_recovered", phase=private, message=private)])
        report = "\n".join(cycle_quality._authentication(run, [({"number": "TC-1"}, result)]))
        self.assertNotIn(private, report)
        self.assertIn("本轮任务 | 打开页面 · 第 1 步 | 暂停后重新确认", report)
        self.assertIn("HTTP 401", report)
        self.assertIn("TC-1 | 核对窗口 | 自动复核", report)
        self.assertIn(diagnostic("sso_recovered")["message"], report)


class Site(base.Site):
    def do_GET(self):
        if self.path not in ("/protected", "/session", "/start", "/sso", "/wrong"):
            return super().do_GET()
        self.server.calls.append(self.path)
        if self.path == "/session":
            return self.send(status=401)
        if self.path == "/start":
            self.send_response(302)
            self.send_header("Location", "/sso")
            self.end_headers()
            return
        if self.path == "/sso":
            return self.send('<script>setTimeout(()=>location.replace("/wrong"),200)</script>')
        fetch = '<script>fetch("/session")</script>' if self.path == "/protected" else ""
        self.send(fetch + """<main><textarea aria-label="消息"></textarea><button>发送</button>
                  <button onclick="fetch('/unexpected')">Search</button><output>Ready</output></main>""")


def serve(test):
    server = test.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), Site))
    Thread(target=server.serve_forever, args=(.03,), daemon=True).start()
    test.addCleanup(server.shutdown)
    server.origin = "http://127.0.0.1:" + str(server.server_port)
    server.calls = []
    return server


@unittest.skipUnless(os.environ.get("NASUS_PERSONAL_CHROMIUM"), "Requires local Chromium.")
class LoginSignals(unittest.IsolatedAsyncioTestCase):
    open_tab = base.ApprovedTabTests.open_tab
    execute = base.ApprovedTabTests.execute

    async def asyncSetUp(self):
        self.qa = self.other = serve(self)
        self.enterContext(patch.object(login_ui, "RECOVERY_SECONDS", 1.5))
        await base.ApprovedTabTests.asyncSetUp(self)

    async def test_session_401_overrides_an_available_chat(self):
        with self.assertRaises(LoginRequired) as raised:
            await self.execute("/protected")
        self.assertEqual(raised.exception.diagnostic, diagnostic("request_denied", phase="open", step=1,
                                                                 status=401, write_uncertain=False))
        self.assertTrue(await login_ui._business_chat(self.page))
        self.assertEqual(self.qa.calls, ["/protected", "/session"])
        self.assertFalse(self.events or any(image for _, image in self.frames))

    async def test_sso_returning_to_another_same_origin_path_stops_before_clicking(self):
        with self.assertRaises(LoginRequired) as raised:
            await self.execute("/start")
        self.assertEqual(raised.exception.diagnostic["code"], "sso_return_mismatch")
        self.assertEqual(self.page.url, self.qa.origin + "/wrong")
        self.assertEqual(self.qa.calls, ["/start", "/sso", "/wrong"])
        self.assertFalse(self.events or any(image for _, image in self.frames))

    async def test_single_failed_probe_recovers_without_reloading(self):
        surface = login_ui._surface
        first = True

        async def probe(*args, **kwargs):
            nonlocal first
            if first:
                first = False
                return "probe_failed"
            return await surface(*args, **kwargs)

        with patch.object(login_ui, "_surface", probe):
            result = await self.execute()
        self.assertEqual(result["status"], "passed")
        self.assertEqual([row["code"] for row in result["login_observations"]], ["sso_recovered"])
        self.assertEqual(self.qa.calls, ["/catalog"])

    async def test_frame_spanning_an_auth_transition_is_discarded(self):
        entry = self.qa.origin + "/catalog"
        async with login_ui.active_tab(self.page, self.qa.origin, False, lambda: False, entry=entry) as scope:
            await self.page.goto(entry)

            async def transition(**_):
                # Both frame boundaries see the same business page.
                await self.page.evaluate("""() => {
                    history.pushState({}, "", "/sso")
                    history.replaceState({}, "", "/catalog")
                }""")
                return b"frame-during-transition"

            with patch.object(self.page, "screenshot", transition):
                self.assertIsNone(await runner._capture(self.page, None, scope))
            self.assertTrue(await runner._capture(self.page, None, scope))
            self.assertEqual([row["code"] for row in scope.observations], ["sso_recovered"])


@unittest.skipUnless(os.environ.get("NASUS_PERSONAL_CHROMIUM"), "Requires local Chromium.")
class BuildProbe(unittest.TestCase):
    @patch.object(cycle_login, "_HEADLESS", True)
    def test_build_401_returns_the_parked_tab_and_renews_only_after_confirmation(self):
        server = serve(self)
        manager = cycle_login.LoginManager()
        self.addCleanup(manager.close)
        key = ("project", server.origin)
        entry = server.origin + "/catalog"
        opened = manager.command("project", "open", entry)
        window = manager._windows[key]

        async def wait_for_open():
            await window.opener

        manager._submit(wait_for_open)
        previous = opened["login_id"]
        ready = manager.command("project", "confirm", entry, previous)
        self.assertEqual(ready["state"], "ready")
        page = window.page
        self.assertEqual(page.url, "about:blank")
        cycle = dict(project_id="project", origin=server.origin, _login_id=previous,
                     build_path="/denied", build_field="version")
        with self.assertRaises(LoginRequired) as raised:
            manager.read_build(cycle)
        self.assertEqual(raised.exception.diagnostic, diagnostic("http_denied", phase="http", status=401,
                                                                 write_uncertain=False))
        pending = manager.command("project", "status", entry)
        self.assertEqual(pending["state"], "pending")
        self.assertEqual(pending["diagnostic"], raised.exception.diagnostic)
        self.assertEqual(pending["login_id"], previous)
        self.assertFalse(page.is_closed())
        with self.assertRaises(LoginRequired):
            manager.require(*key, previous)

        async def manual_return():
            await page.get_by_role("link", name="返回被测系统登录").click(timeout=3000)
            await page.wait_for_url(entry, timeout=3000)

        manager._submit(manual_return)
        renewed = manager.command("project", "confirm", entry, previous)
        self.assertEqual(renewed["state"], "ready")
        self.assertNotIn("diagnostic", renewed)
        self.assertIs(manager._windows[key].page, page)
        self.assertNotEqual(renewed["login_id"], previous)
        manager.require(*key, renewed["login_id"])
        with self.assertRaises(LoginRequired) as stale:
            manager.require(*key, previous)
        self.assertEqual(stale.exception.diagnostic["code"], "window_changed")
        self.assertEqual(server.calls, ["/catalog", "/denied", "/catalog"])
