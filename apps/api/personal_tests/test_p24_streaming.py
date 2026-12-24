"""Slow chat responses, login state and background traffic are independent signals."""
import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from threading import Thread
from time import sleep
import unittest

from apps.api.app.personal import cycle_intent, cycle_login, cycle_login_ui, cycle_ui_runner as runner
from apps.api.personal_tests.test_cycle_ui_runner import ui


class BackgroundTraffic(unittest.IsolatedAsyncioTestCase):
    async def test_back_to_back_polls_cannot_extend_the_step_deadline(self):
        class Poll:
            method = "POST"
            url = "https://example.test/poll"
            resource_type = "fetch"
            post_data_buffer = b""

        scope = runner._Traffic("https://example.test", False, lambda: False)
        scope.phase = "action"
        request = Poll()
        scope.requested(request)

        async def poll():
            nonlocal request
            while True:
                await asyncio.sleep(.025)
                # The next poll starts in the same turn as the previous response.
                scope.finished(request)
                request = Poll()
                scope.requested(request)

        task = asyncio.create_task(poll())
        try:
            async with asyncio.timeout(2.5):
                await scope.settle()
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


class Site(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        self.server.calls.append(self.path)
        if self.path in {"/expired", "/partial", "/clicked"}:
            self.send_response(401 if self.path == "/expired" else 204)
            self.end_headers()
            return
        if self.path == "/entry":
            body = """<button hidden id=go onclick="fetch('/clicked')">Search</button><div>Ready</div>
              <script>fetch('/expired').then(()=>go.hidden=false)</script>"""
        else:
            body = """<textarea id=query></textarea><button id=send>发送</button>
              <div data-role=assistant id=answer></div>
              <script>
                send.onclick=async()=>{
                  const response=await fetch("API/ask", {method:"POST",body:query.value});
                  const stream=response.body.pipeThrough(new TextDecoderStream()).getReader();
                  while(true){
                    const chunk=await stream.read();
                    if(chunk.done) break;
                    answer.textContent+=chunk.value;
                    if(answer.textContent==="巴") fetch("/partial");
                  }
                };
              </script>""".replace("API/ask", self.server.api + "/ask")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(('<!doctype html><link rel=icon href="data:,">' + body).encode())

    def do_POST(self):
        self.server.calls.append(self.path)
        self.rfile.read(int(self.headers["Content-Length"]))
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write("巴".encode())
        self.wfile.flush()
        sleep(2.4)
        self.wfile.write("黎".encode())


@unittest.skipUnless(os.environ.get("NASUS_PERSONAL_CHROMIUM"), "Requires local Chromium.")
class Streaming(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        def serve():
            server = cls.enterClassContext(ThreadingHTTPServer(("127.0.0.1", 0), Site))
            server.origin = f"http://127.0.0.1:{server.server_port}"
            Thread(target=server.serve_forever, args=(.03,), daemon=True).start()
            cls.addClassCleanup(server.shutdown)
            return server
        cls.app, cls.api = serve(), serve()
        cls.app.api = cls.api.origin

    async def asyncSetUp(self):
        from playwright.async_api import async_playwright
        pw = await self.enterAsyncContext(async_playwright())
        browser = await runner._launch(pw)
        self.addAsyncCleanup(browser.close)
        self.page = await browser.new_page(accept_downloads=False)
        await self.page.context.route("**/*", cycle_login._parked)
        self.app.calls, self.api.calls = [], []

    async def execute(self, case, writes):
        return await cycle_login_ui.execute(self.page, self.app.origin, case, lambda _: None,
                                            allow_writes=writes, frame=lambda *_: None, stopping=lambda: False)

    async def test_login_expired_during_initial_same_origin_fetch_prevents_click(self):
        case = dict(case_id="expired", steps=[ui("open", path="/entry"), ui("click", "#go"),
                                               ui("expect_text", "div", "Ready")])
        with self.assertRaises(cycle_login.LoginRequired):
            await self.execute(case, False)
        self.assertIn("/expired", self.app.calls)
        self.assertNotIn("/clicked", self.app.calls)

    async def test_cross_origin_stream_pause_does_not_freeze_a_partial_answer(self):
        content = dict(title="首问", precondition="", steps=[dict(
            action="发送“法国的首都是哪座城市？请只回答中文城市名”", expected="回复包含“巴黎”")])
        case = dict(case_id="chat", auto_ui=True, entry_path="/chat", content=content,
                    steps=cycle_intent.plan(content, "/chat"))
        result = await self.execute(case, True)
        self.assertIn("/partial", self.app.calls)
        self.assertEqual(self.api.calls, ["/ask"])
        self.assertEqual(result["status"], "passed", result)
