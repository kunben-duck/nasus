"""Exercise the unmodified Ex-Web brief with unseen layouts and four loopback services."""
import json
import os
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

import httpx

from apps.api.app.personal import cycle_ui_runner, provider
from apps.api.personal_tests import test_p23_exweb as original, test_p31_exweb as previous

LAYOUTS = ("intro", "preassigned", "remount", "cleared", "heading", "current", "unfamiliar", "region", "start")
_DYNAMIC = ("heading", "current", "unfamiliar", "region", "start")
_NEGATIVE = ("banner", "old-message", "wrong-heading", "history-only", "static-heading")
_CONFIRM = ("confirm_fresh", "proceed")


# The inherited four-origin fixture injects the boot request and routes /new and
# /ask to different services. Class names also change between the two cases.
_PAGE = """<!doctype html><meta charset=utf-8><link rel=icon href="data:,">
  @HISTORY
  <main class="@HASH">
    <header>@ENTRY</header>
    @STATIC
    <section class="@HASH">@MESSAGES</section>
    <footer class="@HASH">
      <button aria-label="Agent">Agent</button>
      <button hidden aria-pressed=false>知识问答</button>
      <textarea aria-label="问题"></textarea>
      <button>发送</button>
    </footer>
  </main>
  <script>
    const eventOf = key => fetch("/events/" + key);
    const allocate = async () => (await fetch("/new",{method:"POST"})).text();
    let allocated, prepared=false;
    function bind(pane) {
      const create=pane.querySelector("header button:last-of-type");
      const [agent,choice,send]=pane.querySelectorAll("footer button");
      const query=pane.querySelector("textarea"), answer=pane.querySelector("section");
      @EXPAND
      if (create) create.onclick=async()=>{
        await eventOf("new-click");
        @RESET
        prepared=true;
      };
      agent.onclick=()=>choice.hidden=false;
      choice.onclick=()=>{
        choice.setAttribute("aria-pressed","true");
        agent.textContent="知识问答";
      };
      send.onclick=async()=>{
        await eventOf("first-send");
        if (!prepared || !!allocated !== @EARLY || !pane.isConnected) {
          await eventOf("unprepared");
          return;
        }
        const key=allocated || await allocate();
        const req=await fetch("/ask/"+key+"/"+choice.getAttribute("aria-pressed"),
                            {method:"POST",body:query.value});
        const [text,summary]=(await req.text()).split("|");
        const bubble=document.createElement("div");
        bubble.dataset.role="assistant";
        bubble.textContent=text;
        answer.replaceChildren(bubble);
        setTimeout(()=>{
          @TITLE
          if (!allocated) {
            @BIND
            eventOf("id-visible");
          }
        },350);
      };
    }
    bind(document.querySelector("main"));
  </script>"""


class GeneralizedChat(previous.UnmarkedChat):
    def do_GET(self):
        if self.path in ("/events/opened-menu", "/events/unprepared"):
            self.server.calls.append(("GET", self.path))
            return self.reply("ok")
        super().do_GET()

    @staticmethod
    def render(text, layout):
        if layout not in (*LAYOUTS, *_NEGATIVE):
            return previous.UnmarkedChat.render(text, layout)
        # In the intro and heading controls only the presence of a known
        # welcome marker differs before the first send.
        intro = ("chat-welcome" if layout in {"heading", "history-only", "wrong-heading", "static-heading"}
                 else "@HASH")
        entry = "<button>新建对话</button>"
        expand = static = history = messages = ""
        reset = f"""answer.innerHTML='<div class="{intro}">你好，请输入问题</div>';"""
        bind = "pane.dataset.chatId=key;"
        title = """const h=document.createElement("h1");
                   h.className="@HASH";
                   h.textContent=summary;
                   pane.querySelector("header").after(h);"""
        if layout not in (*_DYNAMIC, "wrong-heading", "history-only", "static-heading"):
            title += 'h.dataset.testid="session-title";'
        if layout == "preassigned":
            reset = """allocated=await allocate();
                       pane.dataset.chatId=allocated;
                       await eventOf("id-visible");"""
        elif layout == "remount":
            reset = """const next=pane.cloneNode(true);
                       pane.replaceWith(next);
                       bind(next);"""
        elif layout in ("cleared", "old-message"):
            messages = '<div data-role="user">private-previous</div>'
            if layout == "cleared":
                reset += """const overlay=document.createElement("div");
                            overlay.setAttribute("role","dialog");
                            overlay.setAttribute("aria-label","新手引导");
                            overlay.innerHTML="<button>稍后再说</button>";
                            overlay.firstChild.onclick=()=>overlay.remove();
                            pane.append(overlay);"""
            else:
                reset = """answer.insertAdjacentHTML("beforeend",'<div class="@HASH">你好，请输入问题</div>');"""
        elif layout in ("current", "history-only"):
            history = '<aside><button data-chat-id="private-history"><span class="@HASH">法国 行星</span></button></aside>'
            title = ""
            if layout == "current":
                bind = """const row=document.createElement("button");
                          row.dataset.chatId=key;
                          row.setAttribute("aria-current","page");
                          row.innerHTML='<span class="@HASH"></span>';
                          row.firstElementChild.textContent=summary;
                          document.querySelector("aside").prepend(row);"""
        elif layout == "unfamiliar":
            entry = """<button aria-expanded="false" aria-controls="panel">空间会话管理</button>
                       <button id="panel" hidden>开启新话题</button>"""
            expand = """const menu=pane.querySelector("header button:first-child");
                        menu.onclick=()=>{
                            menu.setAttribute("aria-expanded","true");
                            create.hidden=false;
                            eventOf("opened-menu");
                        };"""
            reset = """answer.innerHTML='<div class="@HASH"><span>今天有什么可以帮你？</span></div>';"""
            title = """const h=document.createElement("h1");
                       h.innerHTML='<span class="@HASH"></span>';
                       h.firstElementChild.textContent=summary;
                       pane.querySelector("header").append(h);"""
        elif layout == "start":
            entry = ""
            messages = '<h2 id="lead">从灵感开始</h2><button>从何入手？</button><button>最近发生了什么？</button>'
            expand = """prepared=true;
                        query.setAttribute("aria-describedby","lead");
                        query.oninput=()=>answer.replaceChildren();"""
        elif layout == "region":
            # No conventional landmark, title element, welcome phrase or chat classes.
            static = '<span id="@HASH">工作空间</span>'
            reset = """answer.innerHTML='<h2 id="lead">从灵感开始</h2><button>从何入手？</button><button>最近发生了什么？</button>';
                       query.setAttribute('aria-describedby','lead');"""
            title = "document.getElementById(pane.getAttribute('aria-labelledby')).textContent=summary;"
            bind = "pane.dataset.activeChatId=key;"
        elif layout == "banner":
            reset = """pane.querySelector("header").insertAdjacentHTML("beforeend",
                         '<div role="status">设置已保存</div>');"""
        elif layout == "wrong-heading":
            title = title.replace("h.textContent=summary", 'h.textContent="无关主题"')
        elif layout == "static-heading":
            static = '<h1 class="@HASH">法国 行星</h1>'
            title = ""
        values = dict(HISTORY=history, ENTRY=entry, EXPAND=expand, STATIC=static, MESSAGES=messages,
                      RESET=reset, EARLY="true" if layout == "preassigned" else "false",
                      BIND=bind, TITLE=title, HASH="v" + uuid4().hex[:14])
        page = _PAGE
        if layout == "region":
            page = (page.replace('<main class="@HASH">', '<div role="region" aria-labelledby="@HASH">')
                    .replace("</main>", "</div>").replace('querySelector("main")', "querySelector('[role=region]')"))
        for token, value in values.items():
            page = page.replace("@" + token, value)
        return page


def verify_flow(site, traces):
    layout = site.ui.layout
    start = layout == "start"
    site.assertEqual(previous.observed(site), {"new-click": 0 if start else 2, "first-send": 2, "id-visible": 2})
    site.assertNotIn(("GET", "/events/unprepared"), site.ui.calls)
    if layout == "unfamiliar":
        site.assertEqual(site.ui.calls.count(("GET", "/events/opened-menu")), 2)
    site.assertEqual(len(traces), 2)
    for trace in traces:
        selected = [row for row in trace if row["outcome"] == "selected"]
        states = [r for r in selected if r["goal"] == ("new" if start else "verify_new")]
        site.assertEqual(len(states), 1)
        state = states[0]
        verdict = {"heading": "proceed", "start": "ready"}.get(layout, "confirm_fresh")
        site.assertEqual(state["action"], verdict)
        expected = {"title_absent", "empty_surface", "empty_editor", "stable"}
        if start:
            expected.update({"linked_starters", "ready"})
        elif layout != "heading":
            expected.add("model_confirmed")
        if layout in {"intro", "current", "unfamiliar", "region"}:
            expected.add("new_invitation")
        if layout == "preassigned":
            expected.update({"prebound_id", "fresh_id"})
        else:
            expected.add("bound_id")
        if layout == "cleared":
            expected.add("messages_cleared")
            site.assertTrue(any(r["action"] == "dismiss" and r["outcome"] == "applied" for r in trace))
        if layout == "remount":
            expected.add("composer_reset")
        site.assertTrue(expected <= set(state["evidence"]), state)
        site.assertNotIn("pending_id", state["evidence"])
        actions = [row["action"] for row in selected]
        for action in ("composer", "submit"):
            site.assertEqual(actions.count(action), 1, actions)
        site.assertEqual(actions.count("new"), 0 if start else 1)
        if not start:
            site.assertLess(actions.index("new"), actions.index(state["action"]))
        site.assertLess(actions.index(state["action"]), actions.index("composer"))
        site.assertLess(actions.index("composer"), actions.index("submit"))
        if layout in _DYNAMIC:
            site.assertIn("locate_title", actions)
            located = selected[actions.index("locate_title")]
            site.assertTrue({"dynamic_title", "title_checked"} <= set(located["evidence"]))
            site.assertLess(actions.index("submit"), actions.index("locate_title"))


def choose(view):
    if view["goal"] == "verify_new" and "confirm_fresh" in view["choices"]:
        return dict(action="confirm_fresh", id="")
    return previous.choose(view)


@unittest.skipUnless(os.environ.get("NASUS_PERSONAL_CHROMIUM"), "Requires local Chromium.")
class UnseenLayouts(unittest.TestCase):
    def setUp(self):
        self.post_chat = provider.post_chat
        fixture = self.fixture = previous.UnmarkedHome()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.site = fixture.site
        self.site.ui.RequestHandlerClass = GeneralizedChat
        self.site.policy = choose

    def successful(self, layout):
        p = self.site
        p.ui.layout = layout
        p.exercise(False)
        run, = p.f.read()["runs"]
        verify_flow(p, [row["ui_decisions"] for row in run["results"]])
        for raw in ("private-", "法国", "行星", "巴黎", "木星", "太阳系", "127.0.0.1", "data:image/"):
            self.assertNotIn(raw, str(p.requests_seen))

    def test_no_new_control_on_a_dedicated_first_question_page(self):
        self.successful("start")

    def test_aria_linked_editor_and_region_title(self):
        self.successful("region")

    def test_unknown_welcome_class(self):
        self.successful("intro")

    def test_id_is_allocated_on_click_and_reused_for_first_send(self):
        self.successful("preassigned")

    def test_no_title_and_visually_identical_remount(self):
        self.successful("remount")

    def test_old_messages_cleared_and_safe_overlay_dismissed(self):
        self.successful("cleared")

    def test_unmarked_h1_created_on_first_response(self):
        self.successful("heading")

    def test_current_row_title_excludes_unselected_history(self):
        self.successful("current")

    def test_hidden_menu_and_nested_header_with_random_class(self):
        self.successful("unfamiliar")

    def test_format_rejection_before_submit_and_truncated_title_never_replay_writes(self):
        # Exercise the real provider and CLI observer. Intercept only synthetic
        # model traffic. The four local Chromium services are still real.
        from scripts import verify_personal_ui_agent as cli
        offline = provider.post_chat.side_effect
        resolve = socket.getaddrinfo

        def addresses(host, *args, **kwargs):
            if host == "example.com":
                return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.1", 443))]
            return resolve(host, *args, **kwargs)

        def respond(request):
            body = json.loads(request.content)
            goal = json.loads(body["messages"][1]["content"])["goal"]
            if goal == "submit" and "response_format" in body:
                return httpx.Response(400, json={"error": dict(code="unsupported_parameter", param="response_format")})
            if goal == "locate_title" and body["max_tokens"] == 256:
                partial = dict(message=dict(role="assistant", content='{"action":"locate_'), finish_reason="length")
                return httpx.Response(200, json=dict(choices=[partial], usage=dict(total_tokens=270)))
            return httpx.Response(200, json=offline(None, None, body))

        def route(url, key, body, on_delta=None):
            if body["stream"]:
                return offline(url, key, body, on_delta)
            return self.post_chat(url, key, body)

        output = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(socket, "getaddrinfo", side_effect=addresses))
        requests = self.enterContext(patch.object(httpx.HTTPTransport, "handle_request", side_effect=respond))
        provider.post_chat.side_effect = route
        cli.exercise(self.site, "unfamiliar", output, "offline")
        stats = json.loads((output / "unfamiliar.json").read_text(encoding="utf-8"))
        turns = stats["model_turns"]
        self.assertEqual(requests.call_count, stats["ui_requests"])
        self.assertEqual(len(turns), sum(map(len, stats["trace"])))
        rejections = [t for t in turns if t.get("request_rejected")]
        self.assertTrue(rejections)
        self.assertEqual(stats["format_rejections"], len(rejections))
        self.assertTrue(all(t["goal"] == "submit" and t["json_mode"] and t["http_status"] == 400
                            for t in rejections))
        self.assertEqual(stats["truncations"], 2)
        for trace in stats["trace"]:
            sent, = [r for r in trace if r["goal"] == "submit" and r["outcome"] == "selected"]
            self.assertFalse(sent["json_mode"])
            retry, selected = [r for r in trace if r["goal"] == "locate_title"]
            self.assertEqual((retry["error_code"], retry["outcome"], retry["output_limit"]),
                             ("output_truncated", "adapted", 256))
            self.assertEqual((selected["outcome"], selected["output_limit"]), ("selected", 1024))

    def no_send(self, layout):
        # A fabricated approval cannot add an unavailable action to this state.
        p = self.site
        p.ui.layout = layout
        p.policy = lambda view: (dict(action="confirm_fresh", id="")
                                 if view["goal"] == "verify_new" else choose(view))
        self.fixture.blocked()
        inspections = [v for v in p.requests_seen if v["goal"] == "verify_new"]
        self.assertTrue(inspections)
        for view in inspections:
            self.assertTrue(set(_CONFIRM).isdisjoint(view["choices"]))

    def test_unrelated_status_banner_cannot_confirm_fresh(self):
        self.no_send("banner")

    def test_welcome_text_cannot_override_unremoved_messages(self):
        self.no_send("old-message")

    def rejected_title(self, layout, *, wrong=False):
        p = self.site
        p.ui.layout = layout
        p.start()
        # The local fixture responds within 350 ms. Bound negative-test polling.
        with patch.object(cycle_ui_runner, "TITLE_SECONDS", 2.5):
            self.assertTrue(p.f.service.run_next())
        detail = p.f.read()
        run, = detail["runs"]
        report = run["report"]
        self.assertFalse(report["eligible"])
        self.assertEqual(report["failed" if wrong else "unverified"], 2,
                         [row["summary"] for row in run["results"]])
        self.assertEqual(previous.observed(p), {"new-click": 2, "first-send": 2, "id-visible": 2})
        self.assertEqual(sorted(p.chats.values()), [original.ORDINARY, original.KNOWLEDGE])
        for row in run["results"]:
            last = row["steps"][-1]
            self.assertEqual(last["action"], "expect_text" if wrong else "expect_changed")
            self.assertEqual(last["status"], "failed" if wrong else "unverified")
            self.assertEqual(sum(r["action"] == "locate_title" and r["outcome"] == "selected"
                                 for r in row["ui_decisions"]), int(wrong))
        for raw in ("private-history", "法国", "行星", "无关主题"):
            self.assertNotIn(raw, str(p.requests_seen))

    def test_wrong_heading_fails_keyword_assertion_after_single_send(self):
        self.rejected_title("wrong-heading", wrong=True)

    def test_only_matching_history_title_cannot_pass(self):
        self.rejected_title("history-only")

    def test_static_heading_cannot_be_mistaken_for_generated_title(self):
        self.rejected_title("static-heading")
