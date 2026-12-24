"""Dedicated login tab tests on disposable localhost pages, without any credentials."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from threading import Thread
import time
import unittest
from unittest.mock import patch

from apps.api.app.personal import cycle_login, cycle_login_ui as login_ui, cycle_ui_runner as runner
from apps.api.app.personal.cycle_login import LoginRequired


class Site(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def send(self, text="", status=200):
        data = ('<!doctype html><meta charset="utf-8"><link rel="icon" href="data:,">' + text).encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.server.calls.append(self.path)
        if self.path == "/expired":
            self.send_response(302)
            self.send_header("Location", self.server.other + "/signin?return=private")
            self.end_headers()
        elif self.path == "/form":
            self.send('<input type="password"><button onclick="fetch(\'/unexpected\')">Search</button>')
        elif self.path == "/warning":
            self.send("<div>登录已失效，请重新登录</div>")
        elif self.path == "/denied":
            time.sleep(.3)
            self.send(status=401)
        elif self.path == "/check":
            self.send('<button onclick="fetch(\'/denied\')">Search</button><div>Ready</div>')
        elif self.path == "/ajax":
            self.send('<button onclick="fetch(\'/form\')">Search</button><div>Ready</div>')
        elif self.path == "/ajax-redirect":
            self.send('<button onclick="fetch(\'/expired\').catch(() => fetch(\'/unexpected\'))">Search</button>')
        elif self.path == "/jump":
            self.send(f'<button onclick="location.href=\'{self.server.other}/choose\'">Search</button>')
        elif self.path == "/write":
            self.send('<button onclick="fetch(\'/update\', {method:\'POST\'})">Search</button><div>Ready</div>')
        elif self.path == "/outside":
            self.send(f'<img src="{self.server.other}/asset"><p>Ready</p>')
        else:
            self.send('<button onclick="document.querySelector(\'output\').textContent=\'Ready\'">'
                      'Search</button><output>Start</output>')

    def do_POST(self):
        self.server.calls.append(self.path)
        self.send()


@unittest.skipUnless(os.environ.get("NASUS_PERSONAL_CHROMIUM"), "Set NASUS_PERSONAL_CHROMIUM for real tab checks.")
class ApprovedTabTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        def serve():
            server = ThreadingHTTPServer(("127.0.0.1", 0), Site)
            cls.addClassCleanup(server.server_close)
            Thread(target=server.serve_forever, args=(0.03,), daemon=True).start()
            cls.addClassCleanup(server.shutdown)
            server.origin = "http://127.0.0.1:" + str(server.server_port)
            return server
        cls.qa, cls.other = serve(), serve()
        cls.qa.other = cls.other.origin

    async def asyncSetUp(self):
        from playwright.async_api import async_playwright
        pw = await self.enterAsyncContext(async_playwright())
        browser = await runner._launch(pw)
        self.addAsyncCleanup(browser.close)
        self.browser = browser
        await self.open_tab()
        self.qa.calls = []
        self.other.calls = []
        self.events, self.frames = [], []
        self.enterContext(patch.object(runner, "ASSERT_SECONDS", .55))

    async def open_tab(self):
        self.page = await self.browser.new_page(accept_downloads=False)
        await self.page.context.route("**/*", cycle_login._parked)

    async def execute(self, path="/catalog", writes=False, expected="Ready"):
        def step(action, number=1, selector="", value=""):
            return dict(method="UI", auto=True, source_step=number, selector=selector, value=value, action=action,
                        path=path if action == "open" else "")
        case = dict(case_id="sample", auto_ui=True, content={"steps": [{}]}, entry_path=path, steps=[
            step("open", 0), step("click", selector="Search"), step("expect_text", value=expected)])
        return await login_ui.execute(self.page, self.qa.origin, case, self.events.append, allow_writes=writes,
                                      frame=lambda m, jpeg: self.frames.append((m, jpeg)), stopping=lambda: False)

    async def test_repeated_runs_reuse_only_approved_tab_and_restore_idle_guard(self):
        from playwright.async_api import Error
        before = len(self.page.context.pages)
        for attempt in (1, 2):
            record = await self.execute()
            self.assertEqual(record["status"], "passed", record)
            self.assertEqual(len(self.page.context.pages), before)
            self.assertEqual(self.page.url, "about:blank")
            self.assertEqual(self.qa.calls, ["/catalog"] * attempt)
        self.assertEqual(len(self.events), 6)
        self.assertTrue(any(image for _, image in self.frames))
        with self.assertRaises(Error):
            await self.page.goto(self.qa.origin + "/outside")
        self.assertNotIn("/outside", self.qa.calls)

    async def test_auth_challenges_are_never_clicked_saved_or_treated_as_failures(self):
        for path in ("/expired", "/form", "/warning", "/signin", "/shop#/login"):
            # The owner retires a window as soon as the runner signals expiry.
            with self.subTest(path=path), patch.object(self.page, "screenshot", wraps=self.page.screenshot) as shot:
                with self.assertRaises(LoginRequired):
                    await self.execute(path)
                shot.assert_not_called()
            await self.page.close()
            await self.open_tab()
        self.assertFalse(self.events)
        self.assertFalse(any(image for _, image in self.frames))
        self.assertTrue(any(path.startswith('/signin') for path in self.other.calls))
        self.assertNotIn("/unexpected", self.qa.calls)
        self.assertNotIn("/signin", self.qa.calls)

    async def test_expired_fetch_takes_precedence_over_optimistic_result(self):
        for path in ("/check", "/ajax", "/jump", "/ajax-redirect"):
            with self.subTest(path=path), self.assertRaises(LoginRequired):
                await self.execute(path)
            await self.page.close()
            await self.open_tab()
        self.assertEqual([path for path in self.qa.calls if path != "/unexpected"],
                         ["/check", "/denied", "/ajax", "/form", "/jump", "/ajax-redirect", "/expired"])
        self.assertIn("/choose", self.other.calls)
        self.assertFalse(any("private" in str(m) for m, _ in self.frames))
        self.assertFalse(any(row["status"] == "failed" for row in self.events))

    async def test_native_dependencies_and_query_requests_do_not_grant_additional_actions(self):
        self.assertEqual((await self.execute("/outside"))["status"], "unverified")
        self.assertIn("/asset", self.other.calls)
        # An approved read-only Search action can use POST in the page's JS.
        self.assertEqual((await self.execute("/write"))["status"], "passed")
        self.assertEqual(self.qa.calls.count("/update"), 1)
        self.assertEqual((await self.execute("/write", writes=True))["status"], "passed")
        self.assertEqual(self.qa.calls.count("/update"), 2)
        self.assertEqual((await self.execute(expected="Wrong"))["status"], "failed")

    async def test_never_take_over_an_unparked_or_closed_login_page(self):
        self.assertTrue(await login_ui.is_login(self.page, self.qa.origin))
        await self.page.goto("data:text/plain,NotApproved")
        with self.assertRaises(LoginRequired):
            await self.execute()
        await self.page.close()
        with self.assertRaises(LoginRequired):
            await self.execute()
        self.assertFalse(self.qa.calls or self.events or self.frames)
