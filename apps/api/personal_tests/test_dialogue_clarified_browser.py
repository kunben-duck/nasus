"""Exercise clarified title rules against real browser events on a local test site."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from threading import Thread
from time import sleep
import unittest
from uuid import uuid4


_CAPITAL = "法国的首都是哪座城市？请只回答中文城市名"
_PLANET = "太阳系中最大的行星是哪一颗？请只回答中文名称"
_REPLIES = {("false", _CAPITAL): "巴黎|首都查询", ("true", _PLANET): "木星|太阳系之最"}

_PAGE = """<!doctype html><meta charset="utf-8"><link rel="icon" href="data:,">
<main data-chat-id="previous">
  <button id="create">新建对话</button>
  <h1 aria-label="会话标题" style="min-height:1.5em"></h1>
  <section id="messages"></section>
  <textarea aria-label="问题"></textarea>
  <button id="agent" aria-label="Agent">Agent</button>
  <button id="choice" aria-pressed="false" hidden>知识问答</button>
  <button id="send">发送</button>
</main>
<script>
const pane = document.querySelector("main"), title = document.querySelector("h1");
const agent = document.querySelector("#agent"), choice = document.querySelector("#choice");
const path = location.pathname;
document.querySelector("#create").onclick = async () => {
  pane.dataset.chatId = await (await fetch("/new", {method:"POST"})).text();
  title.textContent = path === "/placeholder" ? "新对话" : "";
};
agent.onclick = () => choice.hidden = false;
choice.onclick = () => {
  choice.setAttribute("aria-pressed", "true");
  agent.textContent = "知识问答";
};
document.querySelector("#send").onclick = async () => {
  const response = await fetch("/ask/" + pane.dataset.chatId + "/" + choice.getAttribute("aria-pressed"),
    {method:"POST", body:document.querySelector("textarea").value});
  const [reply, summary] = (await response.text()).split("|");
  const node = document.createElement("div");
  node.dataset.role = "assistant";
  node.textContent = path === "/wrong" ? "未查询到结果" : reply;
  document.querySelector("#messages").append(node);
  if (path === "/pending") {
    const pending = await fetch("/summary", {method:"POST", body:summary});
    title.textContent = await pending.text();
  } else if (path === "/late") {
    setTimeout(() => title.textContent = summary, 4000);
  } else {
    title.textContent = path === "/unrelated" ? "菜谱大全" : summary;
  }
};
</script>"""


class ChatPage(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def respond(self, text, content_type="text/plain"):
        data = text.encode()
        self.send_response(200)
        self.send_header("Content-Type", content_type + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.respond(_PAGE, "text/html")

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0))).decode()
        if self.path == "/new":
            key = uuid4().hex
            self.server.chats[key] = []
            self.respond(key)
            return
        if self.path == "/summary":
            sleep(3)
            try:
                self.respond(body)
            except (BrokenPipeError, ConnectionResetError):
                pass  # The runner can finish as soon as the reply is stable.
            return
        parts = self.path.split("/")
        if len(parts) != 4 or parts[1] != "ask" or parts[2] not in self.server.chats:
            self.send_error(404)
            return
        submission = (parts[3], body)
        self.server.chats[parts[2]].append(submission)
        self.respond(_REPLIES.get(submission, "模式或问题不匹配|未知主题"))


@contextmanager
def site(path="/chat"):
    with ThreadingHTTPServer(("127.0.0.1", 0), ChatPage) as server:
        server.chats = {}
        worker = Thread(target=server.serve_forever, args=(0.03,), daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}{path}", server.chats
        finally:
            server.shutdown()
            worker.join()


@unittest.skipUnless(os.environ.get("NASUS_PERSONAL_CHROMIUM"), "Requires local Chromium.")
class ClarifiedBrowser(unittest.TestCase):
    def verify(self, path, expected, *, submitted=True):
        from apps.api.personal_tests.test_dialogue_clarifications import start

        with site(path) as (url, chats):
            f = start(self, url)
            outcome = {"passed": "awaiting_signoff", "unverified": "blocked", "failed": "waiting_fix"}
            detail = f.run_once(outcome[expected])
            self.assertEqual(f.calls, ["review"])
            self.assertEqual(detail["delegation"]["clarification_rounds"], 2)
            self.assertFalse(detail["delegation"]["questions"])
            self.assertFalse(detail["preparation_report"]["current"])
            self.assertEqual(len(chats), 2)
            submissions = [[("false", _CAPITAL)], [("true", _PLANET)]] if submitted else [[], []]
            self.assertEqual(sorted(chats.values()), submissions)
            report = detail["runs"][-1]["report"]
            self.assertTrue(report)
            self.assertEqual(report["eligible"], expected == "passed")
            self.assertFalse(detail["signature"])
            self.assertTrue(all(key not in report["markdown"] for key in chats))
            self.assertEqual([row["status"] for row in report["coverage"]], [expected, expected])

    def test_topic_titles_need_not_repeat_the_original_keywords(self):
        self.verify("/chat", "passed")

    def test_unrelated_titles_never_pass_even_with_correct_replies(self):
        self.verify("/unrelated", "unverified")

    def test_a_matching_title_does_not_excuse_a_wrong_answer(self):
        self.verify("/wrong", "failed")

    def test_late_summary_does_not_meet_the_first_reply_deadline(self):
        self.verify("/late", "failed")

    def test_pending_summary_request_does_not_postpone_the_first_reply_deadline(self):
        self.verify("/pending", "failed")

    def test_placeholder_is_not_the_declared_empty_initial_title(self):
        self.verify("/placeholder", "unverified", submitted=False)
