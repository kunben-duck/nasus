"""Unmarked Ex-Web home. A new ID appears only after the first question has been submitted."""
import base64
import json
import os
import unittest
from unittest.mock import patch

from apps.api.app.personal import cycle_ui_runner, provider
from apps.api.personal_tests import test_p23_exweb as original, test_p28_exweb as guided

LAYOUTS = ("unmarked", "unmarked-delayed", "unmarked-late-id")
_SIGNALS = {"new-click", "first-send", "id-visible"}


def observed(site):
    """Count actual browser events on the synthetic server. Keep the ID out of telemetry."""
    return {name: site.ui.calls.count(("GET", "/events/" + name)) for name in sorted(_SIGNALS)}


class UnmarkedChat(guided.GuidedChat):
    def do_GET(self):
        if self.path in {"/events/" + name for name in _SIGNALS}:
            self.server.calls.append(("GET", self.path))
            return self.reply("ok")
        super().do_GET()

    @staticmethod
    def render(text, layout):
        if layout not in (*LAYOUTS, "noop", "missing", "history", "late-id", "drift", "replaced"):
            return guided.GuidedChat.render(text, layout)
        text = guided.GuidedChat.render(text, "lazy").replace('data-chat-id="previous"', '')
        # Keep #/home and the same document throughout. No explicit blank state,
        # welcome class, route or active ID can tell Nasus a new chat was opened.
        text = text.replace('delete pane.dataset.chatId; pane.dataset.chatState="new";',
                            'await fetch("/events/new-click");')
        text = text.replace('pane.dataset.chatState="active";', '')
        if layout == "unmarked-delayed":
            text = text.replace('title.textContent="新对话";', 'setTimeout(()=>title.textContent="新对话",1300);')
        elif layout == "noop":
            text = text.replace('title.textContent="新对话";', '')
        text = text.replace('send.onclick=async()=>{', '''send.onclick=async()=>{
            if (location.hash === "#/home" && !pane.dataset.chatId && !pane.dataset.chatState)
                await fetch("/events/first-send");''')
        if layout in {"drift", "replaced"}:
            change = 'location.hash="/elsewhere"' if layout == "drift" else 'query.replaceWith(query.cloneNode())'
            text = text.replace("id=query", f"id=query oninput='{change}'")
        update = 'pane.dataset.chatId=key; fetch("/events/id-visible");'
        if layout == "missing":
            update = ''
        elif layout == "history":
            text = '<aside><div data-chat-id="private-old">历史</div></aside>' + text
            update = 'pane.dataset.chatId="private-old";'
        delay = {"late-id": 3200, "unmarked-late-id": 6600}.get(layout, 950)
        return text.replace('setTimeout(()=>pane.dataset.chatId=key, 950);',
                            'setTimeout(()=>{' + update + '}, ' + str(delay) + ');')


def verify_flow(site, traces):
    site.assertEqual(observed(site), {"new-click": 2, "first-send": 2, "id-visible": 2})
    site.assertEqual(len(traces), 2)
    for trace in traces:
        state = [row for row in trace if row["goal"] == "verify_new"]
        site.assertTrue(state)
        site.assertEqual((state[-1]["action"], state[-1]["outcome"]), ("proceed", "selected"))
        site.assertTrue({"title_reset", "empty_editor", "empty_surface", "stable", "bound_id"}.issubset(
            state[-1]["evidence"]))
        site.assertIn(state[-1].get("vision"), ("local", "image") if site.ui_vision else ("local",))
        if site.ui.layout == "unmarked-late-id":
            extra, = [r for r in trace if r["goal"] == "verify_identity"]
            site.assertIn(extra["action"], {"wait", "recheck"})
            site.assertEqual(extra["outcome"], "observed")
        actions = [row["action"] for row in trace]
        site.assertLess(actions.index("new"), actions.index("proceed"))
        site.assertLess(actions.index("proceed"), actions.index("composer"))
        site.assertLess(actions.index("composer"), actions.index("submit"))


def choose(view):
    if view["goal"] not in {"verify_new", "verify_identity"}:
        return guided.choose(view)
    action = next(a for a in ("proceed", "recheck", "wait", "stop") if a in view["choices"])
    return dict(action=action, id="")


@unittest.skipUnless(os.environ.get("NASUS_PERSONAL_CHROMIUM"), "Requires local Chromium.")
class UnmarkedHome(unittest.TestCase):
    def setUp(self):
        # Use P28's offline model boundary and all four real loopback HTTP services.
        fixture = guided.UIAgentFlow()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        p = self.site = fixture.probe
        p.ui.RequestHandlerClass = UnmarkedChat
        p.ui.layout = "unmarked"
        p.policy = choose

    def successful(self):
        p = self.site
        p.exercise(False)
        run, = p.f.read()["runs"]
        traces = [row["ui_decisions"] for row in run["results"]]
        verify_flow(p, traces)
        self.assertIn("确认新会话", run["report"]["markdown"])
        for raw in ("上次会话", "太阳系", "法国", "data:image/", "127.0.0.1", "private-"):
            self.assertNotIn(raw, str(p.requests_seen))
        return traces

    def blocked(self, *, sent=False):
        p = self.site
        with patch.object(cycle_ui_runner, "ASSERT_SECONDS", 1.9):
            p.start()
            detail = p.run_cycle("blocked")
        run, = detail["runs"]
        self.assertFalse(run["report"]["eligible"])
        self.assertEqual(run["report"]["unverified"], 2)
        count = 2 if sent else 0
        self.assertEqual(observed(p), {"new-click": 2, "first-send": count, "id-visible": 0})
        self.assertEqual(p.api.calls.count(("POST", "/new")), count)
        self.assertEqual(sum(method == "POST" for method, _ in p.answers.calls), count)
        self.assertEqual(sorted(p.chats.values()), [original.ORDINARY, original.KNOWLEDGE] if sent else [])
        self.assertNotIn("private-old", str(detail))
        with p.f.ws.transaction() as db:
            self.assertFalse(db.execute("SELECT * FROM ui_experience").fetchall())
        return run["results"]

    def test_no_initial_id_or_new_marker_before_either_first_question(self):
        self.successful()

    def test_delayed_title_reset_and_model_visual_recheck_do_not_repeat_click(self):
        p = self.site
        p.ui.layout = "unmarked-delayed"

        def visual(view):
            if view["goal"] == "verify_new" and "visual" in view["choices"] and "visual" not in view["recent"]:
                return dict(action="visual", id="")
            return choose(view)

        p.policy = visual
        for trace in self.successful():
            self.assertIn("visual", [row["action"] for row in trace])

    def test_delayed_id_uses_one_read_only_recheck_and_never_resubmits(self):
        self.site.ui.layout = "late-id"
        with patch.object(cycle_ui_runner, "ASSERT_SECONDS", 1.45):
            for trace in self.successful():
                self.assertEqual([r["action"] for r in trace if r["goal"] == "verify_identity"], ["recheck"])
                self.assertEqual(sum(r["goal"] == "submit" for r in trace), 1)

    def test_same_origin_route_or_editor_replaced_during_fill_cannot_receive_submission(self):
        for layout in ("drift", "replaced"):
            with self.subTest(layout=layout):
                self.site.ui.calls.clear()
                self.site.ui.layout = layout
                self.blocked()

    def exercise_image(self, reject):
        p = self.site
        p.ui_vision = True
        previous, images = provider.post_chat.side_effect, []

        def reply(url, key, body, on_delta=None):
            parts = body["messages"][1]["content"]
            if isinstance(parts, list):
                self.assertEqual(json.loads(parts[0]["text"])["goal"], "verify_new")
                images.append(base64.b64decode(parts[1]["image_url"]["url"].split(",")[1]))
                if reject:
                    raise provider.ModelError("模型请求失败（HTTP 415），仅支持文本。")
                body = dict(body, messages=[body["messages"][0], dict(role="user", content=parts[0]["text"])])
            return previous(url, key, body, on_delta)

        provider.post_chat.side_effect = reply
        for trace in self.successful():
            self.assertEqual([r.get("vision") for r in trace if r["goal"] == "verify_new"],
                             ["image", "local"] if reject else ["image"])
        self.assertEqual(len(images), 2)
        self.assertTrue(all(raw.startswith(b"\x89PNG") for raw in images))
        self.assertNotIn("data:image/", str(p.f.read()))

    def test_only_separately_authorized_comparison_is_sent(self):
        self.exercise_image(False)

    def test_explicit_image_rejection_uses_local_observation_without_another_click(self):
        self.exercise_image(True)

    def test_model_stop_prevents_submission_after_positive_transition(self):
        self.site.policy = lambda v: dict(action="stop", id="") if v["goal"] == "verify_new" else choose(v)
        for row in self.blocked():
            self.assertEqual(row["ui_decisions"][-1]["action"], "stop")

    def test_noop_cannot_be_overruled_by_model(self):
        p = self.site
        p.ui.layout = "noop"
        p.policy = lambda v: dict(action="proceed", id="") if v["goal"] == "verify_new" else choose(v)
        self.blocked()
        for view in p.requests_seen:
            if view["goal"] == "verify_new":
                self.assertNotIn("proceed", view["choices"])

    def test_without_ui_agent_consent_old_home_is_not_treated_as_fresh(self):
        self.site.ui_agent = False
        self.blocked()
        self.assertFalse(self.site.requests_seen)

    def test_missing_or_historical_id_after_first_question_stays_unverified(self):
        for layout in ("missing", "history"):
            with self.subTest(layout=layout):
                p = self.site
                p.ui.layout = layout
                p.chats.clear()
                for server in (p.ui, p.api, p.answers):
                    server.calls.clear()
                for row in self.blocked(sent=True):
                    self.assertIn("未重复发送", row["summary"])
