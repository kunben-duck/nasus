"""Ex-Web home variants with delayed assignment of the first real session ID."""
import base64
import json
import os
import unittest

from apps.api.app.personal import provider
from apps.api.personal_tests import test_p31_exweb as previous

LAYOUTS = ("retained", "sidebar", "welcome", "transient", "renewed", "fleeting")
_NEGATIVE = ("blank-noop", "retained-noop", "retained-history", "retained-stuck", "uncleared")


class RecoveryChat(previous.UnmarkedChat):
    """Count a first-send event only when the fixture's intended pre-send state holds."""

    @staticmethod
    def render(text, layout):
        if layout not in (*LAYOUTS, *_NEGATIVE):
            return previous.UnmarkedChat.render(text, layout)
        text = previous.UnmarkedChat.render(text, "unmarked")
        reset = 'title.textContent="新对话";'
        ready = '!pane.dataset.chatId'
        change = reset
        if layout in ("welcome", "transient", "fleeting"):
            # No title element at all until the first answer arrives.
            text = text.replace('<h1 data-testid=session-title>上次会话</h1>', '')
            text = text.replace('const pane=', 'let pane=')
            change = """answer.innerHTML='<div class="chat-welcome">你好，请输入问题</div>';"""
            if layout == "transient":
                change += """
                    query.addEventListener("input",()=>answer.replaceChildren(), {once:true});
                    agent.addEventListener("click",()=>answer.replaceChildren(), {once:true});"""
            elif layout == "fleeting":
                change += "setTimeout(()=>answer.replaceChildren(),550);"
            ready += ' && !pane.querySelector("h1") && ' + (
                'answer.querySelector(".chat-welcome")' if layout == "welcome" else 'answer.childElementCount===0')
            text = text.replace('setTimeout(()=>title.textContent=summary,300);', """
                setTimeout(()=>{
                    title=document.createElement("h1");
                    title.dataset.testid="session-title";
                    title.textContent=summary;
                    create.after(title);
                },300);""")
        elif layout in ("renewed", "blank-noop"):
            # Identical initial contents, but only a real reset remounts both nodes.
            text = text.replace("上次会话", "新对话").replace('const pane=', 'let pane=')
            change = ""
            if layout == "renewed":
                change = """
                    const next=pane.cloneNode(true);
                    for (const control of [create,agent,choice,send])
                        next.querySelector("#"+control.id).onclick=control.onclick;
                    pane.replaceWith(next);
                    pane=next;
                    title=pane.querySelector("h1");"""
                text = text.replace("create.onclick=async()=>{", """const firstPane=pane, firstEditor=query;
                    create.onclick=async()=>{""")
                ready += " && firstPane!==pane && firstEditor!==query"
        else:
            if layout == "sidebar":
                text = text.replace('<main ', '<aside><button data-chat-id="private-old" aria-current="page">'
                                    '历史会话</button></aside><main ')
                ready = """document.querySelector('aside [aria-current]').dataset.chatId==="private-old" """
                text = text.replace('pane.dataset.chatId=key;', """
                    const old=document.querySelector("aside button");
                    old.removeAttribute("aria-current");
                    const active=old.cloneNode(true);
                    active.dataset.chatId=key; active.setAttribute("aria-current","page");
                    old.before(active);""")
            else:
                text = text.replace('<main >', '<main data-chat-id="private-old">')
                ready = 'pane.dataset.chatId==="private-old"'
            if layout in ("sidebar", "uncleared"):
                text = text.replace('<section id=answer></section>',
                                    '<section id=answer><div data-role=user>private-prior</div></section>')
                if layout == "sidebar":
                    change += "answer.replaceChildren();"
            if layout == "retained-noop":
                change = ""
            elif layout in ("retained-history", "retained-stuck"):
                if layout == "retained-history":
                    text = text.replace('<main ', '<aside><div data-chat-id="private-history">历史</div></aside><main ')
                text = text.replace('pane.dataset.chatId=key; fetch("/events/id-visible");',
                                    'pane.dataset.chatId="private-history";' if layout == "retained-history" else '')
            ready += ' && title.textContent==="新对话" && !answer.childElementCount'
        return text.replace(reset, change).replace('!pane.dataset.chatId', ready)


def verify_flow(site, traces):
    site.assertEqual(previous.observed(site), {"new-click": 2, "first-send": 2, "id-visible": 2})
    site.assertEqual(len(traces), 2)
    expected = {
        "retained": {"stale_id", "title_reset", "visual_changed"},
        "sidebar": {"stale_id", "title_reset", "messages_cleared"},
        "renewed": {"composer_reset"},
    }.get(site.ui.layout, {"title_absent", "welcome"})
    for trace in traces:
        checks = [row for row in trace if row["goal"] == "verify_new"]
        site.assertTrue(checks, trace)
        selected = checks[-1]
        site.assertEqual((selected["action"], selected["outcome"]), ("proceed", "selected"))
        proof = set(selected["evidence"])
        site.assertTrue({"bound_id", "empty_surface", "empty_editor", "stable"} | expected <= proof, selected)
        site.assertNotIn("pending_id", proof)
        site.assertIn(selected.get("vision"), ("local", "screenshot") if site.ui_screenshot else ("local",))
        actions = [row["action"] for row in trace]
        site.assertLess(actions.index("new"), actions.index("proceed"))
        site.assertLess(actions.index("proceed"), actions.index("composer"))
        site.assertLess(actions.index("composer"), actions.index("submit"))


@unittest.skipUnless(os.environ.get("NASUS_PERSONAL_CHROMIUM"), "Requires local Chromium.")
class RecoveryHome(unittest.TestCase):
    def setUp(self):
        fixture = self.fixture = previous.UnmarkedHome()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.site = fixture.site
        self.site.ui.RequestHandlerClass = RecoveryChat

    def successful(self, layout):
        p = self.site
        p.ui.layout = layout
        p.exercise(False)
        run, = p.f.read()["runs"]
        traces = [row["ui_decisions"] for row in run["results"]]
        verify_flow(p, traces)
        self.assertIn("确认新会话", run["report"]["markdown"])
        for raw in ("上次会话", "太阳系", "法国", "data:image/", "127.0.0.1", "private-"):
            self.assertNotIn(raw, str(p.requests_seen))
        self.assertNotIn("private-", str(run))
        return traces

    def test_old_active_id_is_only_replaced_after_first_submission(self):
        self.successful("retained")

    def test_old_highlight_in_history_stays_until_first_answer(self):
        self.successful("sidebar")

    def test_first_answer_mounts_title_in_welcome_pane(self):
        self.successful("welcome")

    def test_welcome_removed_by_agent_selection_or_typing(self):
        self.successful("transient")

    def test_welcome_disappears_while_checking_the_empty_pane(self):
        self.successful("fleeting")

    def test_new_pane_and_editor_replace_empty_home(self):
        self.successful("renewed")

    def exercise_screenshot(self, reject):
        self.site.ui_screenshot = True
        reply, images = provider.post_chat.side_effect, []

        def observe(url, key, body, on_delta=None):
            parts = body["messages"][1]["content"]
            if isinstance(parts, list):
                self.assertEqual([part["type"] for part in parts], ["text", "image_url"])
                self.assertEqual(json.loads(parts[0]["text"])["goal"], "verify_new")
                prefix, data = parts[1]["image_url"]["url"].split(",", 1)
                self.assertEqual(prefix, "data:image/png;base64")
                images.append(base64.b64decode(data, validate=True))
                if reject:
                    raise provider.ImageInputRejected()
                body = dict(body, messages=[body["messages"][0], dict(role="user", content=parts[0]["text"])])
            return reply(url, key, body, on_delta)

        provider.post_chat.side_effect = observe
        for trace in self.successful("retained"):
            checks = [r for r in trace if r["goal"] == "verify_new"]
            self.assertIn("screenshot", [row.get("vision") for row in checks])
            if reject:
                self.assertEqual(checks[-1].get("vision"), "local")
        self.assertGreaterEqual(len(images), 2)
        self.assertTrue(all(raw.startswith(b"\x89PNG") for raw in images))
        self.assertNotIn("data:image/", str(self.site.f.read()))

    def test_separately_authorized_screenshot_pair_is_not_persisted(self):
        self.exercise_screenshot(reject=False)

    def test_screenshot_rejection_falls_back_without_replaying_new(self):
        self.exercise_screenshot(reject=True)

    def test_unchanged_home_or_old_messages_cannot_be_overruled(self):
        p = self.site
        p.policy = lambda v: dict(action="proceed", id="") if v["goal"] == "verify_new" else previous.choose(v)
        for layout in ("blank-noop", "retained-noop", "uncleared"):
            with self.subTest(layout=layout):
                p.ui.calls.clear()
                p.ui.layout = layout
                self.fixture.blocked()
        for view in p.requests_seen:
            if view["goal"] == "verify_new":
                self.assertNotIn("proceed", view["choices"])

    def test_existing_or_historical_id_after_submission_does_not_trigger_a_retry(self):
        p = self.site
        for layout in ("retained-history", "retained-stuck"):
            with self.subTest(layout=layout):
                p.ui.layout = layout
                p.chats.clear()
                for server in (p.ui, p.api, p.answers):
                    server.calls.clear()
                for row in self.fixture.blocked(sent=True):
                    self.assertIn("未重复发送", row["summary"])
                    self.assertNotIn("bound_id", str(row["ui_decisions"]))

    def test_without_model_permission_stale_badge_does_not_authorize_writes(self):
        self.site.ui.layout = "retained"
        self.site.ui_agent = False
        self.fixture.blocked()
        self.assertFalse(self.site.requests_seen)
