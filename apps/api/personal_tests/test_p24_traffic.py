"""Native browser networking, verified against disposable loopback services."""
import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from threading import Event, Thread
import unittest
from unittest.mock import patch

from apps.api.app.personal import cycle_login, cycle_login_ui, cycle_ui_runner as runner
from apps.api.personal_tests.test_cycle_ui_runner import ui


class Site(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def reply(self, text, media="text/plain", status=200):
        self.server.calls.append((self.command, self.path))
        data = text.encode()
        self.send_response(status)
        self.send_header("Content-Type", media + ";charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        if self.path == "/native":
            self.send_header("Set-Cookie", "theme=teal; Path=/")
        if self.path == "/json":
            self.send_header("Access-Control-Allow-Origin", self.headers["Origin"])
            self.send_header("Access-Control-Allow-Methods", "POST")
            self.send_header("Access-Control-Allow-Headers", "X-Test-Profile")
            self.send_header("Access-Control-Allow-Credentials", "true")
        self.end_headers()
        self.wfile.write(data)

    def do_OPTIONS(self):
        self.reply("")

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if self.path == "/json":
            self.reply("native" if self.headers.get("Cookie") == "theme=teal" and
                       self.headers.get("X-Test-Profile") == "local" else "missing")
        else:
            self.reply("sent")

    def do_GET(self):
        if self.path == "/sw.js":
            return self.reply("self.addEventListener('activate', e=>e.waitUntil(clients.claim()))",
                              "application/javascript")
        if self.path == "/offline":
            return self.reply("unavailable", status=503)
        if self.path == "/stream":
            self.server.stream.set()
            self.server.release.wait(10)
            return
        if self.path == "/outside":
            return self.reply('<p>private</p><button id=save onclick="fetch(\'/unexpected\')">Save</button>',
                              "text/html")
        api = self.server.api
        pages = {
            "/native": f"""<iframe src="{api}/frame"></iframe><img src="{api}/logo">
                <script>
                  const options = {{method:"POST", body:"page", credentials:"include",
                                    headers:{{"X-Test-Profile":"local"}}}};
                  Promise.all([
                    fetch("{api}/json", options).then(r=>r.text()),
                    fetch("{api}/no-cors", options).then(()=>"unexpected", ()=>"denied"),
                    fetch("/offline").then(r=>r.status),
                    fetch("/own", {{method:"POST"}}).then(r=>r.text())
                  ]).then(results=>out.innerText=results.join(" "));
                </script>""",
            "/navigate": f"""<button id=go onclick="location.href='{api}/outside'">Go</button>""",
            "/frame": "<span>Frame</span>",
            "/logo": "",
            "/worker": """<script>
                navigator.serviceWorker.register('/sw.js').then(()=>navigator.serviceWorker.ready)
                  .then(()=>out.innerText="registered")
                </script>""",
            "/streaming": """<button id=go>Search</button><script>
                go.onclick = () => {fetch('/stream', {method:'GET'});out.innerText='ready'}
                </script>""",
            "/error": "<p>fake success</p>",
        }
        if self.path == "/socket":
            body = f"""<script>
                let ws=new WebSocket('{self.server.socket_url}');
                ws.onmessage=e=>out.innerText=e.data
                </script>"""
        else:
            body = pages.get(self.path, "")
        self.reply('<!doctype html><link rel="icon" href="data:,"><p id=out></p>' + body,
                   "text/html", status=503 if self.path == "/error" else 200)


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
        cls.main, cls.api = serve(), serve()
        cls.main.api = cls.api.api = cls.api.origin

    def setUp(self):
        for server in self.main, self.api:
            server.calls = []
        self.main.stream, self.main.release = Event(), Event()
        self.addCleanup(self.main.release.set)
        self.frames = []

    def execute(self, path, *, confirmed=False):
        steps = [ui("open", path=path)]
        if path in {"/navigate", "/streaming"}:
            steps.append(ui("click", "#go"))
        if path == "/navigate":
            steps.append(ui("click", "#save"))
        expected = {"/native": "native denied 503 sent", "/socket": "connected", "/worker": "registered"}
        steps.append(ui("expect_text", "#out", expected.get(path, "ready")))
        options = dict(origin=self.main.origin, case=dict(case_id="example", steps=steps),
                       progress=lambda _: None, allow_writes=path == "/navigate",
                       frame=lambda m, jpeg: self.frames.append((m, jpeg)), stopping=lambda: False)

        async def logged_in():
            from playwright.async_api import async_playwright
            async with async_playwright() as pw:
                browser = await runner._launch(pw)
                try:
                    page = await browser.new_page(accept_downloads=False)
                    await page.context.route("**/*", cycle_login._parked)
                    result = await cycle_login_ui.execute(page, **options)
                    self.assertEqual(page.url, "about:blank")
                    return result
                finally:
                    await browser.close()
        with patch.object(runner.cycle_runner, "_resolve", side_effect=AssertionError("no manual DNS")):
            result = asyncio.run(logged_in()) if confirmed else runner.execute(**options)
        self.assertNotIn("network", result)
        return result

    def test_native_fetch_credentials_preflight_frames_and_page_post_under_read_only_grant(self):
        for confirmed in (False, True):
            with self.subTest(confirmed=confirmed):
                self.main.calls.clear()
                self.api.calls.clear()
                result = self.execute("/native", confirmed=confirmed)
                self.assertEqual(result["status"], "passed", result)
                self.assertIn(("GET", "/frame"), self.api.calls)
                self.assertIn(("GET", "/logo"), self.api.calls)
                self.assertIn(("OPTIONS", "/no-cors"), self.api.calls)
                self.assertNotIn(("POST", "/no-cors"), self.api.calls)
                self.assertEqual(self.api.calls.count(("POST", "/json")), 1)
                self.assertIn(("POST", "/own"), self.main.calls)

    def test_script_navigation_does_not_transfer_agent_control_or_evidence(self):
        result = self.execute("/navigate")
        self.assertEqual(result["status"], "unverified", result)
        self.assertIn(("GET", "/outside"), self.api.calls)
        self.assertNotIn(("GET", "/unexpected"), self.api.calls)
        self.assertEqual(len(result["steps"]), 2)
        self.assertIsNone(self.frames[-1][1])

    def test_document_failure_is_not_business_success(self):
        result = self.execute("/error")
        self.assertEqual(result["status"], "unverified", result)
        self.assertIn("HTTP 503", result["summary"])

    def test_registered_service_worker(self):
        self.assertEqual(self.execute("/worker")["status"], "passed")
        self.assertIn(("GET", "/sw.js"), self.main.calls)

    def test_background_long_poll_never_requires_network_idle(self):
        result = self.execute("/streaming", confirmed=True)
        self.assertTrue(self.main.stream.is_set())
        self.assertEqual(result["status"], "passed", result)

    def test_websocket_reaches_both_browser_modes(self):
        from websockets.sync.server import serve
        with serve(lambda connection: connection.send("connected"), "127.0.0.1", 0) as server:
            self.main.socket_url = f"ws://127.0.0.1:{server.socket.getsockname()[1]}/"
            Thread(target=server.serve_forever, daemon=True).start()
            for confirmed in (False, True):
                with self.subTest(confirmed=confirmed):
                    result = self.execute("/socket", confirmed=confirmed)
                    self.assertEqual(result["status"], "passed", result)
