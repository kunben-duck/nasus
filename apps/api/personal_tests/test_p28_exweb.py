"""A simulated provider for deterministic CI. Exercise the actual JSON transport and Chromium."""
import json
import os
import unittest

from apps.api.app.personal import provider
from apps.api.personal_tests import test_p23_exweb as original, test_p25_exweb as adaptive


class GuidedChat(adaptive.AdaptiveChat):
    """Two plausible menus, an unexpected overlay and a non-standard chat entry."""

    def do_GET(self):
        if self.path in {"/config?opened=styles", "/config?opened=chats"}:
            self.server.calls.append(("GET", self.path))
            return self.reply("ok")
        super().do_GET()

    @staticmethod
    def render(text, layout):
        if layout not in {"guided", "reused"}:
            return adaptive.AdaptiveChat.render(text, layout)
        text = text.replace('<button id=create>新建对话</button>', """
            <div role=dialog aria-label="新手引导" id=welcome>
              <button onclick="welcome.remove()">稍后再说</button>
            </div>
            <header>
              <button id=styles aria-expanded=false aria-controls=themes>外观偏好</button>
              <button id=chats aria-expanded=false aria-controls=tools>空间会话管理</button>
            </header>
            <div id=themes hidden>配色方案</div>
            <aside id=tools hidden><button id=create>开启新话题</button></aside>
            <div data-nasus-mask><button>private-title</button></div>
            <script>
              for (const [el,panel] of [[styles,themes],[chats,tools]]) {
                el.onclick=()=>{
                    el.setAttribute('aria-expanded', 'true');
                    panel.hidden=false;
                    fetch('/config?opened='+el.id);
                };
              }
            </script>""")
        if layout == "reused":
            # Move the chat menu to a different position. Re-render the revealed
            # button once after opening the menu, as a reactive UI might do.
            text += """<script>
              styles.before(chats);
              chats.addEventListener('click', () => setTimeout(() => {
                  const fresh = create.cloneNode(true);
                  fresh.onclick = create.onclick;
                  create.replaceWith(fresh);
              }, 650));
            </script>"""
        return text.replace('aria-label=Agent>Agent', 'aria-label=选择助手>选择助手')


def choose(view):
    for action in ("ready", "dismiss", "proceed", view["goal"], "expand"):
        if action in view["choices"]:
            return dict(action=action, id="")
        for el in view["controls"]:
            if action in el["actions"] and (action != "expand" or "会话" in el["label"]):
                return dict(action=action, id=el["id"])
    return dict(action="wait", id="")


@unittest.skipUnless(os.environ.get("NASUS_PERSONAL_CHROMIUM"), "Requires local Chromium.")
class UIAgentFlow(unittest.TestCase):
    def setUp(self):
        p = self.probe = original.MultiOriginExWeb()
        p.handler = GuidedChat
        p.title = "Ex-Web 首问与标题 · UI 主控"
        p.ui_agent = True
        self.addCleanup(p.doCleanups)
        p.setUp()
        p.ui.layout = "guided"
        p.requests_seen = []
        p.policy = choose

        def reply(url, key, body, on_delta=None):
            if body["stream"]:
                return p.f.reply(url, key, body, on_delta)
            view = json.loads(body["messages"][1]["content"])
            p.requests_seen.append(view)
            data = p.policy(view)
            return dict(choices=[dict(message=dict(role="assistant", content=json.dumps(data)),
                                      finish_reason="stop")], usage=dict(total_tokens=21))
        provider.post_chat.side_effect = reply

    def test_controller_selects_real_targets_and_reuses_scoped_experience(self):
        p = self.probe
        for retry in (False, True):
            p.ui.layout = "reused" if retry else "guided"
            p.f.calls.clear()
            p.api.calls.clear()
            p.chats.clear()
            p.requests_seen.clear()
            p.exercise(False)
            run = p.f.read()["runs"][0]
            self.assertEqual([v["goal"] for v in p.requests_seen].count("submit"), 2)
            self.assertIn("UI 主控模型决策", run["report"]["markdown"])
            self.assertIn("关闭引导", run["report"]["markdown"])
            self.assertNotIn("private-title", str(p.requests_seen))
            self.assertNotIn("法国", str(p.requests_seen))
            self.assertNotIn("太阳系", str(p.requests_seen))
            self.assertNotIn("127.0.0.1", str(p.requests_seen))
            self.assertNotIn(("GET", "/config?opened=styles"), p.ui.calls)
            paths = [v["experience"] for v in p.requests_seen if v["goal"] == "new" and not v["recent"]]
            self.assertEqual(paths, [["dismiss","expand","new"]] * 2 if retry else [[], []])
            for view in p.requests_seen:
                if view["goal"] == "submit":
                    self.assertIs(view["state"]["draft_verified"], True)
                if view["feedback"] == "observe_after_dismiss":
                    self.assertEqual(view["state"].get("previous_target"), choose(view)["id"] if retry else None)
            for row in run["results"]:
                decisions = row["ui_decisions"]
                self.assertEqual([d["action"] for d in decisions[:3]], ["dismiss", "expand", "new"])
                self.assertTrue(all(d["tokens"] == 21 for d in decisions))
                self.assertNotIn("label", str(decisions))

    def test_invalid_answer_is_corrected_once_without_replaying_a_write(self):
        p = self.probe
        p.ui.layout = "blank"
        p.policy = lambda v: (dict(action="submit", id="stale") if
                              v["goal"] == "submit" and not v["feedback"] else choose(v))
        p.exercise(True)
        for row in p.f.read()["runs"][0]["results"]:
            self.assertEqual([d["outcome"] for d in row["ui_decisions"][-2:]], ["rejected","selected"])

    def test_model_stop_prevents_local_fallback_and_no_experience_is_learned(self):
        p = self.probe
        p.ui.layout = "icon"
        p.policy = lambda v: dict(action="stop", id="")
        p.start()
        detail = p.run_cycle("blocked")
        self.assertFalse(p.chats)
        self.assertFalse(detail["runs"][0]["report"]["eligible"])
        self.assertEqual(len(p.requests_seen), 2)
        with p.f.ws.transaction() as db:
            self.assertFalse(db.execute("SELECT * FROM ui_experience").fetchall())

    def test_unknown_response_is_not_automatically_retried(self):
        p = self.probe
        def timeout(view):
            raise provider.ModelError("private-error", unknown=True)
        p.policy = timeout
        p.start()
        detail = p.run_cycle("blocked")
        self.assertEqual(len(p.requests_seen), 2)
        self.assertNotIn("private-error", str(detail))
        self.assertFalse(p.chats)
        for r in detail["runs"][0]["results"]:
            self.assertIn("结果未知", r["summary"])
