"""P19 browser evidence from a disposable chat page. No real login, model, or service."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from threading import Thread
import time
import unittest
from unittest.mock import patch

from apps.api.app.personal import (cycle_dynamic, cycle_environment, cycle_intent, cycle_targets,
                                   cycle_ui, cycle_ui_runner as runner)


_PAGE = """<!doctype html><meta charset=utf-8><link rel=icon href="data:,">
<main data-conversation-id="previous">
<button id=create>新建会话</button><h1 class=chat-title>历史会话</h1>
<textarea aria-label="问题" id=question></textarea><button id=submitQuery>发送</button>
<button id=agent>Agent</button><div role=option aria-selected=false hidden id=choice>知识问答</div>
<div id=messages></div></main>
<script>
const mode=location.pathname, heading=document.querySelector('h1');
create.onclick=()=>{
 document.querySelector('main').dataset.conversationId='private-instance';
 heading.textContent=mode==='/wrong'?'新会话':'新对话';
};
agent.onclick=()=>choice.hidden=false;
choice.onclick=()=>{
 if(mode==='/refused') return;
 if(mode==='/unknown') {choice.hidden=true;return;}
 if(mode==='/label') {choice.hidden=true;agent.textContent='知识问答';return;}
 if(mode==='/replaced') heading.textContent='新会话';
 if(mode==='/history') messages.innerHTML='<div data-message-role="assistant">旧消息</div>';
 choice.setAttribute('aria-selected','true');
};
question.oninput=()=>{
 if(mode==='/reverted') choice.setAttribute('aria-selected','false');
};
submitQuery.onclick=async()=>{
 const body=question.value;
 const answer=await (await fetch(mode==='/slow'?'/slow-reply':'/reply',{method:'POST',body})).text();
 const bubble=document.createElement('div');
 bubble.dataset.messageRole='assistant';bubble.textContent='private-temp';
 messages.append(bubble);
 bubble.dataset.status='streaming';
 setTimeout(()=>{
  bubble.dataset.status='done';bubble.textContent='private-'+answer;
  setTimeout(()=>{
   heading.textContent=mode==='/outside'?'其他主题':body.includes('法国')?'法国首都查询':'太阳系最大的行星';
   messages.insertAdjacentHTML('beforeend','<span>法国</span>');
  },mode==='/slow'?1400:100);
 },mode==='/slow'?1100:10);
};
</script>"""


class Site(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def respond(self, text):
        body = text.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.respond(_PAGE)

    def do_POST(self):
        data = self.rfile.read(int(self.headers["Content-Length"])).decode()
        self.server.writes.append(data)
        if self.path == "/slow-reply":
            time.sleep(1.7)
        self.respond("巴黎" if "法国" in data else "木星")


_PLAIN = ("发送“法国的首都是哪座城市？请只回答中文城市名”", "回复包含“巴黎”，会话标题发生变化，会话标题包含“法国”")
_AGENT = ("点击“Agent”按钮，点击“知识问答”，发送“太阳系中最大的行星是哪一颗？请只回答中文名称”",
          "回复包含“木星”，会话标题发生变化，会话标题包含“行星”")


class TitleScope(unittest.TestCase):
    def test_keyword_matching_requires_explicit_chat_title_containment(self):
        for expected, contains in [('会话标题应该包含“法国”', True), ('“会话标题”包含“法国”', True),
                                   ('会话标题等于“法国”', False), ('会话标题中显示“法国”', False),
                                   ('页面包含“法国”', False), ('页面显示“会话标题包含”', False)]:
            with self.subTest(expected=expected):
                content = dict(steps=[dict(action=_PLAIN[0], expected=expected)])
                steps = cycle_ui.check_coverage(cycle_intent.plan(content, "/"), content, "/")
                self.assertEqual(cycle_dynamic._contains_title(steps[-1], {"content": content}), contains)


@unittest.skipUnless(os.environ.get("NASUS_PERSONAL_CHROMIUM"), "Requires local Chromium.")
class Browser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qa = ThreadingHTTPServer(("127.0.0.1", 0), Site)
        cls.addClassCleanup(cls.qa.server_close)
        Thread(target=cls.qa.serve_forever, args=(0.03,), daemon=True).start()
        cls.addClassCleanup(cls.qa.shutdown)

    def setUp(self):
        self.enterContext(patch.object(runner, "ASSERT_SECONDS", 1.0))
        self.enterContext(patch.object(runner, "TITLE_SECONDS", 1.6))
        self.enterContext(patch.object(runner, "REPLY_SECONDS", 5.0))
        self.enterContext(patch.object(cycle_targets, "RESOLVE_SECONDS", 0.8))

    def execute(self, row, path="/", expected="passed", writes=1, *, initial_title="新对话"):
        self.qa.writes = []
        frames = []
        content = dict(title="对话", precondition="", steps=[dict(action=row[0], expected=row[1])])
        case = dict(case_id="test", entry_path=path, auto_ui=True, content=content,
                    steps=cycle_intent.plan(content, path),
                    environment=dict(instance="AC-001", mode="fresh", initial_title=initial_title),
                    _instances=cycle_environment.Instances())
        result = runner.execute(f"http://127.0.0.1:{self.qa.server_port}", case, lambda _: None,
                                allow_writes=True, stopping=lambda: False,
                                frame=lambda meta, image: frames.append(meta))
        self.assertEqual(result["status"], expected, result)
        self.assertEqual(len(self.qa.writes), writes)
        self.assertNotIn("private-", str((frames, result)))
        return result

    def test_contains_matches_only_the_rendered_title(self):
        self.execute(_PLAIN)
        result = self.execute(_PLAIN, "/outside", "failed")
        self.assertIn("标题未包含", result["summary"])

    def test_exact_title_still_requires_exact_text(self):
        result = self.execute((_PLAIN[0], "回复包含“巴黎”，会话标题等于“法国”"), expected="failed")
        self.assertIn("标题与预期不一致", result["summary"])

    def test_agent_selection_has_visible_evidence_before_send(self):
        for path in ("/", "/label"):
            with self.subTest(path=path):
                result = self.execute(_AGENT, path)
                self.assertIn("已核对 Agent 选中状态", next(s["actual"] for s in result["steps"] if s["action"] == "send"))

    def test_unselected_unknown_and_reverted_agents_never_submit(self):
        for path in ("/refused", "/unknown", "/reverted"):
            with self.subTest(path=path):
                result = self.execute(_AGENT, path, "unverified", 0)
                self.assertIn("Agent", result["summary"])

    def test_declared_initial_title_checked_again_after_agent_switch(self):
        for path in ("/wrong", "/replaced"):
            with self.subTest(path=path):
                result = self.execute(_AGENT, path, "unverified", 0)
                self.assertIn("初始标题", result["summary"])

    def test_captured_baseline_and_empty_chat_checked_even_without_declared_title(self):
        for path, detail in (("/replaced", "初始标题"), ("/history", "已出现消息")):
            with self.subTest(path=path):
                result = self.execute(_AGENT, path, "unverified", 0, initial_title=None)
                self.assertIn(detail, result["summary"])

    def test_slow_request_stream_and_delayed_summary(self):
        # Both the response and the final title can be slower than a normal UI action.
        with patch.object(runner, "ACTION_SECONDS", 1.5), patch.object(runner, "TITLE_SECONDS", 3.0):
            self.execute(_PLAIN, "/slow")
