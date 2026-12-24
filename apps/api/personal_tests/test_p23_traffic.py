"""Disposable origins only. The login-mode test has no real account or credentials."""
import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from threading import Event, Thread
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import httpx

from apps.api.app.personal import (cycle_environment, cycle_intent, cycle_login_ui,
                                   cycle_runner, cycle_ui_runner as runner)
from apps.api.personal_tests.test_cycle_ui_runner import ui


class ResourcePolicy(unittest.TestCase):
    def setUp(self):
        self.scope = runner._Traffic("https://app.example", False, lambda: False)
        self.scope.origins = {"https://static.example"}

    def request(self, target, kind="fetch", method="GET"):
        return self.scope.validate(SimpleNamespace(resource_type=kind, method=method), httpx.URL(target))

    def test_exact_resource_grants_do_not_expand_page_or_write_access(self):
        self.assertTrue(self.request("https://static.example:443/a.js", "script"))
        self.assertFalse(self.scope.permitted(httpx.URL("https://static.example")))
        for target in ["http://static.example", "https://static.example:8443", "https://other.static.example",
                       "https://someone@static.example/private", "https://0.0.0.0/hidden"]:
            with self.subTest(target=target), self.assertRaises(runner._Unavailable):
                self.request(target)
        with self.assertRaises(runner._Unavailable):
            self.request("https://static.example", "document")
        self.assertFalse(self.scope.network[-1]["grantable"])
        with self.assertRaises(runner._Unavailable):
            self.request("https://static.example", "fetch", "POST")
        self.assertFalse(self.scope.network[-1]["grantable"])
        with self.assertRaises(runner._Unavailable):
            self.request("https://static.example/internal?token=redacted")
        self.assertFalse(self.scope.network[-1]["grantable"])
        self.assertNotIn("redacted", str(self.scope.network))
        self.assertNotIn("someone", str(self.scope.network))
        self.assertNotIn("hidden", str(self.scope.network))

    def test_warning_limit_does_not_hide_a_required_dependency(self):
        for index in range(50):
            self.assertFalse(self.request(f"https://cdn{index}.example/private", "font"))
        for path in ("one", "two"):
            with self.assertRaises(runner._Unavailable):
                self.request(f"https://data.example/private/{path}?id=internal", "script")
        self.assertLessEqual(len(self.scope.network), runner._MAX_DIAGNOSTICS)
        blocked = [r for r in self.scope.network if r["severity"] == "blocked"]
        self.assertEqual(blocked, [dict(origin="https://data.example", resource_type="script", method="GET",
                                        phase="open", step=1, severity="blocked", grantable=True)])
        self.assertNotIn("private", str(self.scope.network))
        self.assertNotIn("internal", str(self.scope.network))


class Site(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def reply(self, text, *, html=False):
        self.server.calls.append((self.command, self.path, {k.lower() for k in self.headers}))
        data = text.encode()
        self.send_response(200)
        self.send_header("Content-Type", ("text/html" if html else "text/plain") + ";charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        if html:
            self.send_header("Set-Cookie", "test-theme=teal; Path=/")
        elif self.path != "/no-cors":
            self.send_header("Access-Control-Allow-Origin", self.headers.get("Origin", "*"))
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Test-Profile, Authorization")
            self.send_header("Access-Control-Allow-Credentials", "true")
        self.end_headers()
        self.wfile.write(data)

    def do_OPTIONS(self):
        if self.path == "/cancel":
            self.server.stopped.set()
        self.reply("")

    def do_POST(self):
        self.rfile.read(int(self.headers.get("content-length", 0)))
        self.reply("sent")

    def do_GET(self):
        if not hasattr(self.server, "api"):
            self.reply("checked")
            return
        api, static = self.server.api, self.server.static
        endpoint = {"/preflight-denied": "/no-cors", "/stop": "/cancel"}.get(self.path, "/json")
        send_json = f"""<p></p><script>
            fetch("{api}{endpoint}",{{method:"POST",body:"{{}}",headers:{{"Content-Type":"application/json"}}}})
              .then(r=>r.text()).then(text=>document.querySelector("p").textContent="ready "+text)
            </script>"""
        pages = {
            "/assets": f'<img src="{static}/logo?test=hidden"><img src="{static}/icon"><p>ready</p>',
            "/startup": f"""<script>
                fetch("{api}/private?test=hidden"); fetch("{static}/private")
                </script><p>ready</p>""",
            "/written": f"""<script>
                fetch("/start",{{method:"POST"}}).then(() => fetch("{api}/private"))
                </script><p>ready</p>""",
            "/prepare": f"""<main data-chat-id="start"><button id=create>新建会话</button>
                <script>create.onclick=()=>fetch("{api}/private",{{method:"POST"}})</script></main>""",
            "/denied": f"""<script>fetch("{api}/no-cors")</script><p>ready</p>""",
            "/preflight-denied": send_json,
            "/preflight": send_json,
            "/stop": send_json,
            "/test": f"""<img src="{static}/logo?test=hidden"><button id=check>Check</button><p></p>
                <script>
                const options={{credentials:"include",headers:{{"X-Test-Profile":"local",Authorization:"test"}}}};
                check.onclick=async()=>{{
                   const r=await fetch("{api}/check",options);
                   const w=await fetch("{api}/send",{{...options,method:"POST",body:"example"}});
                   document.querySelector("p").textContent=await r.text()+await w.text();
                }}
                </script>""",
            "/navigate": f"""<button id=check onclick="location.href='{api}/outside'">Check</button>""",
        }
        self.reply('<!doctype html><meta charset="utf-8"><link rel="icon" href="data:,">' + pages[self.path],
                   html=True)


@unittest.skipUnless(os.environ.get("NASUS_PERSONAL_CHROMIUM"), "Requires local Chromium.")
class TrafficBrowser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        def serve():
            server = ThreadingHTTPServer(("127.0.0.1", 0), Site)
            server.origin = f"http://127.0.0.1:{server.server_port}"
            cls.addClassCleanup(server.server_close)
            Thread(target=server.serve_forever, args=(.03,), daemon=True).start()
            cls.addClassCleanup(server.shutdown)
            return server
        cls.main, cls.api, cls.static = serve(), serve(), serve()
        cls.main.api, cls.main.static = cls.api.origin, cls.static.origin

    def setUp(self):
        for server in self.main, self.api, self.static:
            server.calls = []
        self.api.stopped = Event()
        self.events = []

    def options(self, path, grant=False):
        steps = [ui("open", path=path)]
        if path in {"/test", "/navigate"}:
            steps.append(ui("click", "#check"))
        steps.append(ui("expect_text", "p", "checkedsent" if path == "/test" else "ready"))
        case = dict(case_id="example", steps=steps, _browser_origins=[self.api.origin] if grant else [])
        if path == "/prepare":
            content = dict(title="test", precondition="", steps=[dict(action="发送“测试首问”",
                                                                     expected="回复包含“测试首问”，会话标题发生变化")])
            case.update(auto_ui=True, steps=cycle_intent.plan(content, path), content=content, entry_path=path,
                        environment=dict(instance="AC-001", mode="fresh"), _instances=cycle_environment.Instances(),
                        _prepare_event=self.events.append)
        return dict(origin=self.main.origin, case=case, progress=lambda _: None, allow_writes=True,
                    frame=lambda *_: None, stopping=lambda: False)

    def test_blocked_images_warn_without_contacting_the_service(self):
        with patch.object(cycle_runner, "_resolve", wraps=cycle_runner._resolve) as resolve:
            result = runner.execute(**self.options("/assets"))
        self.assertEqual(result["status"], "passed", result)
        self.assertEqual(resolve.call_count, 1)
        self.assertFalse(self.static.calls)
        self.assertEqual(len(result["network"]), 1)
        self.assertEqual(result["network"][0]["severity"], "warning")
        self.assertNotIn("hidden", str(result))

    def test_initial_dependencies_are_collected_together_and_never_resolved(self):
        with patch.object(cycle_runner, "_resolve", wraps=cycle_runner._resolve) as resolve:
            result = runner.execute(**self.options("/startup"))
        self.assertEqual(result["status"], "unverified", result)
        self.assertIn("network", result, result)
        self.assertTrue(result["network_replay_safe"])
        self.assertEqual(resolve.call_count, 1)
        self.assertEqual({r["origin"] for r in result["network"]}, {self.api.origin, self.static.origin})
        self.assertNotIn("hidden", str(result))
        self.assertFalse(self.api.calls or self.static.calls)

    def test_open_with_prior_write_cannot_be_replayed_silently(self):
        result = runner.execute(**self.options("/written"))
        self.assertEqual(result["status"], "unverified", result)
        self.assertIn("network", result, result)
        self.assertFalse(result["network_replay_safe"])
        self.assertEqual([row[1] for row in self.main.calls], ["/written", "/start"])
        self.assertFalse(self.api.calls)

    def test_setup_click_and_business_click_are_distinct_from_page_load(self):
        for path, phase, step in (("/prepare", "prepare", 1), ("/test", "action", 2)):
            with self.subTest(phase=phase):
                result = runner.execute(**self.options(path))
                self.assertEqual(result["status"], "unverified", result)
                self.assertIn("network", result, result)
                self.assertFalse(result["network_replay_safe"])
                denied, = [r for r in result["network"] if r["severity"] == "blocked"]
                self.assertEqual((denied["phase"], denied["step"]), (phase, step))
                self.assertTrue(denied["grantable"])
                self.assertFalse(self.api.calls or self.static.calls)
        self.assertTrue(any("会话准备" in event for event in self.events))
        self.assertFalse(any("业务操作" in event for event in self.events))

    def check_grant(self, result):
        self.assertEqual(result["status"], "passed", result)
        self.assertEqual([r[1] for r in self.api.calls], ["/check", "/send"])
        for _, _, headers in self.api.calls:
            self.assertFalse(headers & {"cookie", "authorization", "x-test-profile", "referer"})
        self.assertFalse(self.static.calls)
        self.assertEqual([r["severity"] for r in result["network"]], ["warning"])

    def test_cors_required_for_api_response_and_before_non_simple_write(self):
        for path, commands in [("/denied", ["GET"]), ("/preflight-denied", ["OPTIONS"]),
                               ("/preflight", ["OPTIONS", "POST"])]:
            with self.subTest(path=path):
                self.api.calls.clear()
                result = runner.execute(**self.options(path, grant=True))
                self.assertEqual([r[0] for r in self.api.calls], commands)
                if path == "/preflight":
                    self.assertEqual(result["status"], "passed", result)
                else:
                    self.assertEqual(result["status"], "unverified", result)
                    self.assertIn("CORS", result["summary"])

    def test_stop_during_preflight_does_not_send_the_write(self):
        options = self.options("/stop", grant=True)
        options["stopping"] = self.api.stopped.is_set
        with self.assertRaises(InterruptedError):
            runner.execute(**options)
        self.assertEqual([r[0] for r in self.api.calls], ["OPTIONS"])

    def test_granted_api_is_pinned_once_and_cannot_take_over_the_page(self):
        with patch.object(cycle_runner, "_resolve", wraps=cycle_runner._resolve) as resolve:
            self.check_grant(runner.execute(**self.options("/test", grant=True)))
        self.assertEqual(resolve.call_count, 2)
        self.api.calls = []
        result = runner.execute(**self.options("/navigate", grant=True))
        self.assertEqual(result["status"], "unverified")
        self.assertFalse(result["network"][0]["grantable"])
        self.assertFalse(self.api.calls)

    def test_login_tab_uses_anonymous_transport_for_granted_dependencies(self):
        async def run():
            from playwright.async_api import async_playwright
            async with async_playwright() as pw:
                browser = await runner._launch(pw)
                try:
                    page = await browser.new_page(service_workers="block", accept_downloads=False)
                    await page.context.route("**/*", lambda route: route.abort())
                    result = await cycle_login_ui.execute(page, **self.options("/test", grant=True))
                    self.assertEqual(page.url, "about:blank")
                    self.check_grant(result)
                finally:
                    await browser.close()
        asyncio.run(run())
