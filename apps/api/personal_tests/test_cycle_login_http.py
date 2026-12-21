"""The logged-in API runner uses exactly one confirmed browser context per request."""
import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from threading import Thread
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from apps.api.app.personal import cycle_login_http as login_http, cycle_runner as runner
from apps.api.app.personal.cycle_login import LoginRequired
from apps.api.app.personal.storage import Conflict

ORIGIN = "http://127.0.0.1:19120"
READ = dict(method="GET", path="/orders", status=200, field="available", expected=True)
WRITE = dict(method="POST", path="/orders", status=201, body={"city": "上海"})


class BrowserHTTPTests(unittest.TestCase):
    def setUp(self):
        self.send = AsyncMock()
        self.context = SimpleNamespace(request=SimpleNamespace(fetch=self.send), is_closed=lambda: False)
        self.events = []

    def reply(self, status=200, raw=b'{"available":true,"build":10}', media="application/json", **headers):
        response = SimpleNamespace(status=status, headers={"content-type": media, **headers},
                                   body=AsyncMock(return_value=raw), dispose=AsyncMock())
        self.send.return_value = response
        return response

    def fetch(self, step):
        return asyncio.run(login_http.request(self.context, ORIGIN, step))

    def execute(self, *steps, writes=False):
        return login_http.execute(self.fetch, ORIGIN, dict(case_id="test", steps=steps),
                                  self.events.append, allow_writes=writes)

    def test_build_and_assertion_use_the_confirmed_transport_only(self):
        response = self.reply()
        with patch.object(runner, "_request", side_effect=AssertionError("anonymous request")):
            self.assertEqual(login_http.read_build(self.fetch, ORIGIN, "/version", "build"), "10")
            self.assertEqual(self.execute(READ)["status"], "passed")
            self.assertEqual(self.execute({**READ, "expected": 1})["status"], "failed")
            with self.assertRaises(LoginRequired):
                login_http.read_build(None, ORIGIN, "/version", "build")
        self.assertEqual(response.dispose.await_count, 3)
        self.assertEqual(self.send.await_args_list[0].args, (ORIGIN + "/version",))
        for call in self.send.await_args_list:
            self.assertEqual(call.kwargs["max_redirects"], 0)
            self.assertEqual(call.kwargs["max_retries"], 0)
            self.assertEqual(set(call.kwargs["headers"]), {"Accept", "Accept-Encoding"})

    def test_unauthorized_or_invalid_plans_reject_before_any_request(self):
        for step in (WRITE, {**READ, "path": "//elsewhere/path"}, {**READ, "path": "/a/../orders"}):
            with self.assertRaises(Conflict):
                self.execute(READ, step)
        with self.assertRaises(LoginRequired):
            login_http.execute(None, ORIGIN, dict(case_id="test", steps=[READ]), self.events.append,
                               allow_writes=False)
        self.assertEqual(self.execute({**READ, "path": "/sso/login"})["status"], "unverified")
        self.send.assert_not_awaited()
        self.reply(201)
        self.assertEqual(self.execute(WRITE, writes=True)["status"], "passed")
        self.assertEqual(self.send.await_args.kwargs["method"], "POST")
        self.assertEqual(self.send.await_args.kwargs["data"], '{"city":"上海"}'.encode())

    def test_expiry_interrupts_without_retry_assertion_or_following_steps(self):
        for status in (401, 403, 419, 440, 301, 302, 303, 307, 308):
            with self.subTest(status=status):
                before = self.send.await_count
                response = self.reply(status)
                with self.assertRaises(LoginRequired):
                    self.execute(WRITE, READ, writes=True)
                self.assertEqual(self.send.await_count, before + 1)
                response.dispose.assert_awaited_once()
                response.body.assert_not_awaited()
        for media in ("text/html; charset=UTF-8", "text/plain"):
            self.reply(raw=b"  <!doctype html><html>Sign in</html>", media=media)
            with self.assertRaises(LoginRequired):
                login_http.read_build(self.fetch, ORIGIN, "/version", "build")
        self.context.is_closed = lambda: True
        with self.assertRaises(LoginRequired):
            self.execute(READ)
        self.assertEqual(self.events, [])

    def test_business_mismatch_transient_error_and_bounds(self):
        self.reply(404, b'{"reason":"private-data"}')
        self.assertEqual(self.execute(READ)["status"], "failed")
        for status, raw in [(503, b""), (200, b"x" * (runner.MAX_RESPONSE + 1)),
                            (200, b'{"available":true,"available":false}')]:
            response = self.reply(status, raw)
            self.assertEqual(self.execute(READ)["status"], "unverified")
            response.dispose.assert_awaited_once()
        response = self.reply(**{"content-length": str(runner.MAX_RESPONSE + 1)})
        self.assertEqual(self.execute(READ)["status"], "unverified")
        response.body.assert_not_awaited()
        self.send.side_effect = TimeoutError("private-data")
        self.assertEqual(self.execute(READ)["status"], "unverified")
        self.assertNotIn("private-data", str(self.events))
        with self.assertRaises(Conflict):
            login_http.read_build(Mock(return_value=(200, {"build": False})), ORIGIN, "/version", "build")


@unittest.skipUnless(os.environ.get("NASUS_PERSONAL_CHROMIUM"), "Requires real Chromium")
class DedicatedBrowserTests(unittest.IsolatedAsyncioTestCase):
    async def test_context_request_and_no_redirect(self):
        from playwright.async_api import async_playwright

        paths = []
        posts = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                posts.append(self.rfile.read(int(self.headers["Content-Length"])))
                self.send_response(201)
                self.end_headers()

            def do_GET(self):
                paths.append(self.path)
                if self.path == "/expired":
                    self.send_response(302)
                    self.send_header("Location", "/sign-in")
                    self.end_headers()
                else:
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(b'{"available":true}')

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(server.shutdown)
        origin = f"http://127.0.0.1:{server.server_port}"
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(executable_path=os.environ["NASUS_PERSONAL_CHROMIUM"])
            context = await browser.new_context()
            result = await login_http.request(context, origin, runner.Step(**READ))
            self.assertEqual(result, (200, {"available": True}))
            result = await login_http.request(context, origin, runner.Step(**WRITE))
            self.assertEqual(result, (201, None))
            with self.assertRaises(LoginRequired):
                await login_http.request(context, origin, runner.Step(**{**READ, "path": "/expired"}))
            await context.close()
            await browser.close()
        self.assertEqual(paths, ["/orders", "/expired"])
        self.assertEqual(posts, ['{"city":"上海"}'.encode()])
