"""Exercise real business conversations using a disposable local site and synthetic data."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from threading import Lock, Thread
import unittest
from unittest.mock import patch

from apps.api.app.personal import cycle_environment, cycle_intent, cycle_login_ui, cycle_ui_runner as runner


_PAGE = """<!doctype html><meta charset=utf-8><link rel=icon href="data:,">
<aside></aside><main data-conversation-id="private-original">
<button id=create>新建会话</button><h1 aria-label="会话标题" id=title>private-original-title</h1>
<textarea id=input aria-label="问题"></textarea><button id=send>发送</button>
<input type=file aria-label="附件" id=upload>
<div id=chat><div data-role=assistant>private-historical-reply</div></div></main>
<script>
const area = document.querySelector('main'), titleEl = document.getElementById('title');
const mode=location.pathname;
function load(key, reply) {
  area.dataset.conversationId = key;
  titleEl.innerText = reply ? 'private-title' : mode === '/blank' ? '' : '新对话';
  chat.replaceChildren();
  if(reply) {
    let message = document.createElement('div');
    message.dataset.role = 'assistant'; message.innerText = reply;
    chat.append(message);
  }
}
for(let key of __HISTORY__) {
  let row = document.createElement('button');
  row.dataset.conversationId = key; row.innerText = 'private-history';
  row.onclick = () => load(key, 'private-prior');
  document.querySelector('aside').append(row);
}
if(mode === '/ambiguous') create.after(create.cloneNode(true));
if(mode === '/drift') input.oninput=() => area.dataset.conversationId='private-original';
if(mode === '/draft') input.value='private-unsent';
create.onclick = async () => {
  const key=await (await fetch('/create',{method:'POST'})).text();
  if (mode === '/old') load('private-original');
  else if (mode === '/collision') load('private-repeated');
  else load(key);
};
send.onclick = async () => {
  const body = input.value;
  await fetch('/send/' + area.dataset.conversationId, {method:'POST',body});
  load(area.dataset.conversationId, 'private-reply-' + body);
  input.value='';
};
upload.onchange = async () => {
  await fetch('/upload/' + area.dataset.conversationId,{method:'POST',body:upload.files[0]});
  if (titleEl.innerText === '新对话') titleEl.innerText='预算.v2';
};
</script>"""


class Site(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def respond(self, body):
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        with self.server.lock:
            keys = json.dumps(self.server.created)
        self.respond(_PAGE.replace("__HISTORY__", keys).encode())

    def do_POST(self):
        data = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        with self.server.lock:
            self.server.calls.append((self.path, data))
            reply = "ok"
            if self.path == "/create":
                reply = "private-created-" + str(len(self.server.created) + 1)
                self.server.created.append(reply)
        self.respond(reply.encode())


_CHAT = ("发送“测试首问”", "回复包含“测试首问”，会话标题发生变化")
_FOLLOW = ("发送“第二问”", "回复包含“第二问”")
_UPLOAD = ("已有会话，仅上传“预算.v2.xlsx”", "会话标题保持不变")
_EMPTY = ("会话不存在，仅上传“预算.v2.xlsx”", "会话标题显示“预算.v2”")


@unittest.skipUnless(os.environ.get("NASUS_PERSONAL_CHROMIUM"), "Requires local Chromium.")
class Browser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qa = ThreadingHTTPServer(("127.0.0.1", 0), Site)
        cls.qa.lock = Lock()
        cls.origin = f"http://127.0.0.1:{cls.qa.server_port}"
        cls.addClassCleanup(cls.qa.server_close)
        Thread(target=cls.qa.serve_forever, args=(0.03,), daemon=True).start()
        cls.addClassCleanup(cls.qa.shutdown)

    def setUp(self):
        self.instances = cycle_environment.Instances()
        self.qa.calls, self.qa.created = [], []
        self.messages, self.frames = [], []
        self.enterContext(patch.object(runner, "ASSERT_SECONDS", 2.6))

    def options(self, row, path="/", instance="AC-001", mode="fresh", writes=True):
        content = dict(title="test", precondition="", steps=[dict(action=row[0], expected=row[1])])
        case = dict(case_id="test", entry_path=path, auto_ui=True, content=content, steps=cycle_intent.plan(content, path),
                    environment=dict(instance=instance, mode=mode), _instances=self.instances,
                    _prepare_event=self.messages.append)
        return dict(origin=self.origin, case=case, progress=lambda _: None, allow_writes=writes,
                    frame=lambda meta, image: self.frames.append(meta), stopping=lambda: False)

    def execute(self, row, expected="passed", **options):
        result = runner.execute(**self.options(row, **options))
        self.assertEqual(result["status"], expected, result)
        self.assertNotIn("private-", str((result, self.messages, self.frames)))
        return result

    def test_new_instances_in_parallel_never_seed_the_first_question(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            tasks = [pool.submit(self.execute, _CHAT, path=path, instance="AC-00" + str(i))
                     for i, path in enumerate(["/", "/blank"], 1)]
            for task in tasks:
                task.result()
        sent = [(path, body.decode()) for path, body in self.qa.calls if path.startswith("/send")]
        self.assertEqual(sorted(sent), [(f"/send/private-created-{i}", "测试首问") for i in (1, 2)])
        self.assertTrue(any("独立" in msg for msg in self.messages))
        self.assertTrue(any("会话" in f["assertion"] for f in self.frames if f["phase"] == "live"))

    def test_existing_preparation_is_separate_from_upload_evidence(self):
        result = self.execute(_UPLOAD, mode="existing")
        self.assertEqual([p for p, _ in self.qa.calls], ["/create", "/send/private-created-1", "/upload/private-created-1"])
        self.assertEqual(self.qa.calls[1][1].decode(), cycle_environment.SEED)
        self.assertNotIn("send", [s["action"] for s in result["steps"]])
        self.assertNotIn("private-", str(self.messages))

    def test_default_title_is_a_new_session_not_its_final_assertion(self):
        self.execute(_EMPTY)
        self.assertEqual([p for p, _ in self.qa.calls], ["/create", "/upload/private-created-1"])

    def test_continuation_selects_only_the_instance_created_by_this_run(self):
        self.execute(_CHAT)
        self.execute(_FOLLOW, mode="continue")
        self.instances = cycle_environment.Instances()
        self.execute(_FOLLOW, "unverified", mode="continue")
        self.assertEqual([p for p, _ in self.qa.calls], ["/create", "/send/private-created-1", "/send/private-created-1"])

    def test_repeated_id_never_reused_for_a_sibling(self):
        self.execute(_CHAT, path="/collision")
        self.execute(_CHAT, "unverified", path="/collision", instance="AC-002")
        self.assertEqual([p for p, _ in self.qa.calls], ["/create", "/send/private-repeated", "/create"])

    def test_ambiguous_or_unverified_preparation_never_sends(self):
        self.execute(_CHAT, "unverified", writes=False)
        self.execute(_CHAT, "unverified", path="/ambiguous")
        self.assertFalse(self.qa.calls)
        self.execute(_CHAT, "unverified", path="/old")
        self.execute(_CHAT, "unverified", path="/drift")
        self.execute(_CHAT, "unverified", path="/draft", instance="AC-002")
        self.assertEqual([p for p, _ in self.qa.calls], ["/create"] * 3)

    def test_login_window_reselects_dependency_and_parks_again(self):
        async def run():
            from playwright.async_api import async_playwright
            async with async_playwright() as pw:
                browser = await runner._launch(pw)
                try:
                    page = await browser.new_page(service_workers="block", accept_downloads=False)
                    await page.context.route("**/*", lambda route: route.abort())
                    for row, mode in ((_CHAT, "fresh"), (_FOLLOW, "continue")):
                        result = await cycle_login_ui.execute(page, **self.options(row, mode=mode))
                        self.assertEqual(result["status"], "passed", result)
                        self.assertEqual(page.url, "about:blank")
                finally:
                    await browser.close()
        asyncio.run(run())
        self.assertEqual([p for p, _ in self.qa.calls], ["/create", "/send/private-created-1", "/send/private-created-1"])
