"""P25 end-to-end tests against variants of the original four-origin Ex-Web fixture."""
from contextlib import contextmanager
import os
import unittest
from unittest.mock import patch

from apps.api.app.personal import cycle_events, cycle_experience, cycle_store, cycle_ui_runner
from apps.api.personal_tests import test_p23_exweb as exweb


class AdaptiveChat(exweb.ExWeb):
    def reply(self, text):
        if self.path == exweb.PATH.split("#")[0]:
            text = self.render(text, self.server.ui.layout)
        super().reply(text)

    @staticmethod
    def render(text, layout):
        button = '<button id=create>新建对话</button>'
        if layout == "sidebar":
            return text.replace(button, """
                <button aria-label="展开侧边栏" onclick="setTimeout(()=>panel.hidden=false,400)">☰</button>
                <aside id=panel hidden><div id=create>新建对话</div></aside>""")
        if layout == "icon":
            return text.replace(button, '<button id=create title="新建会话">+</button>')
        if layout == "lazy":
            text = text.replace(button, '<button data-testid=new-chat id=create>+</button>')
        else:
            text = text.replace('data-chat-id="previous"', 'data-chat-state="new"')
            text = text.replace('上次会话', '新对话').replace(button, '<div hidden id=create></div>')
        # Client does not allocate a business ID until the single user submission.
        text = text.replace('pane.dataset.chatId=await (await fetch("/new",{method:"POST"})).text();',
                            'delete pane.dataset.chatId; pane.dataset.chatState="new";')
        text = text.replace('const req=await fetch("/ask/"+pane.dataset.chatId',
                            '''const key=await (await fetch("/new",{method:"POST"})).text();
                               pane.dataset.chatState="active";
                               setTimeout(()=>pane.dataset.chatId=key, 950);
                               const req=await fetch("/ask/"+key''')
        if layout == "blank":
            # A transient mode change hides the composer after the single click.
            text = text.replace('agent.onclick=()=>choice.hidden=false;', """agent.onclick=()=>{
                agent.hidden=true; query.hidden=true; pane.setAttribute('aria-busy','true');
                setTimeout(()=>{pane.removeAttribute('aria-busy'); query.hidden=false;
                                choice.hidden=false; agent.hidden=false;}, 500);
            };""")
        if layout == "unknown":
            text = text.replace('pane.dataset.chatId=key', 'void key')
        if layout == "old":
            text = '<aside><div data-chat-id="private-old">历史</div></aside>' + text
            text = text.replace('pane.dataset.chatId=key', 'pane.dataset.chatId="private-old"')
        if layout == "drift":
            text = text.replace('id=query', 'id=query oninput="pane.dataset.chatId=\'private-old\'"')
        # The business controls are also different from the P24 fixture.
        return (text.replace('class=chat-title', 'data-testid=session-title')
                .replace('aria-label=问题', 'data-testid=chat-input')
                .replace('<button id=send>发送</button>', '<button title="发送" id=send>➤</button>')
                .replace('<button id=agent aria-label=Agent>Agent</button>',
                         '<div id=agent data-testid=agent-trigger>🤖</div>')
                .replace('<button hidden id=choice aria-pressed=false>知识问答</button>',
                         '<div hidden id=choice aria-pressed=false>知识问答</div>')
                .replace('node.dataset.role="assistant"', 'node.dataset.testid="assistant-reply"'))


@contextmanager
def site(layout):
    probe = exweb.MultiOriginExWeb()
    probe.handler = AdaptiveChat
    probe.title = "Ex-Web 普通对话与知识问答 · P25"
    try:
        probe.setUp()
        probe.ui.layout = layout
        yield probe
    finally:
        probe.doCleanups()


def memory(probe):
    f = probe.f
    with f.ws.transaction() as db:
        cycle = cycle_store.get(db, f.pid, f.id)
    learned = cycle_experience.Experience.load(f.ws, cycle)
    return {kind: learned.preferred(kind) for kind in ("new", "agent", "option", "title", "composer", "submit", "reply")}


def events(probe):
    with probe.f.ws.transaction() as db:
        return [e["text"] for e in cycle_events.events(db, probe.f.id, limit=1000) if e["kind"] == "progress"]


@unittest.skipUnless(os.environ.get("NASUS_PERSONAL_CHROMIUM"), "Requires local Chromium.")
class AdaptiveExWeb(unittest.TestCase):
    def test_blank_home_delayed_identity_and_custom_chat_controls(self):
        with site("blank") as probe:
            probe.exercise(False)
            self.assertEqual(memory(probe), dict(new="blank", agent="attribute", option="semantic",
                                                 title="attribute", composer="attribute", submit="attribute", reply="attribute"))
            self.assertTrue(any("空白页" in e for e in events(probe)))
            self.assertTrue(any("仅重查当前空白页" in e for e in events(probe)))

    def test_open_sidebar_and_relearn_after_same_project_redesign(self):
        with site("sidebar") as probe:
            probe.exercise(False)
            self.assertTrue(any("展开侧栏" in e for e in events(probe)))
            self.assertEqual(memory(probe)["new"], "custom")
            probe.ui.layout = "icon"
            probe.chats.clear()
            probe.api.calls.clear()
            probe.f.calls.clear()
            probe.exercise(False)
            self.assertEqual(memory(probe)["new"], "label")
            self.assertTrue(any("定位方式已变化" in e for e in events(probe)))

    def test_confirmed_login_and_single_new_chat_click_before_lazy_allocation(self):
        with site("lazy") as probe:
            probe.exercise(True)
            self.assertEqual(memory(probe)["new"], "testid")

    def test_missing_or_reused_marker_after_send_is_not_replayed(self):
        for layout in ("unknown", "old"):
            with self.subTest(layout=layout), site(layout) as probe, patch.object(cycle_ui_runner, "ASSERT_SECONDS", 1.7):
                probe.start()
                detail = probe.run_cycle("blocked")
                self.assertEqual([len(chat) for chat in probe.chats.values()], [1, 1])
                self.assertFalse(any(memory(probe).values()))
                self.assertNotIn("private-old", str(detail))
                for outcome in detail["runs"][0]["results"]:
                    self.assertIn("未重复发送", outcome["summary"])

    def test_changed_identity_while_composing_stops_both_questions(self):
        with site("drift") as probe:
            probe.start()
            detail = probe.run_cycle("blocked")
            self.assertFalse(probe.chats)
            self.assertFalse(any(memory(probe).values()))
            for outcome in detail["runs"][0]["results"]:
                self.assertIn("空白会话已变化", outcome["summary"])
