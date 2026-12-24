"""Run the original Ex-Web task with Chromium's own multi-origin network stack."""
from http.server import ThreadingHTTPServer
import os
from threading import Thread
from time import monotonic, sleep
import unittest
from unittest.mock import patch

from apps.api.app.personal import (agent_service, agent_store, browser_runtime, cycle_events,
                                   cycle_login, cycle_store)
from apps.api.app.personal.storage import new_id
from apps.api.personal_tests import test_delegate_flow, test_p19_dialogue as original

PATH = "/eureka/aiassistant/#/home"
ENVIRONMENT = "Ex-Web 多服务本地模拟 · 离线模型响应 · Playwright + Chromium"
ORDINARY = [("false", "法国的首都是哪座城市？请只回答中文城市名")]
KNOWLEDGE = [("true", "太阳系中最大的行星是哪一颗？请只回答中文名称")]


class ExWeb(original.ChatPage):
    """Four local origins for the UI, bootstrap configuration, sessions and answers."""
    def end_headers(self):
        if self.path != "/optional":
            self.send_header("Access-Control-Allow-Origin", self.server.ui.origin)
        super().end_headers()

    def do_GET(self):
        self.server.calls.append(("GET", self.path))
        if self.path == "/welcome":
            return self.reply('<!doctype html><link rel=icon href="data:,">Ready')
        if self.path.startswith("/intranet-only?"):
            self.send_response(302)
            self.send_header("Location", "/config")
            self.end_headers()
            return
        if self.path in {"/config", "/theme", "/optional"}:
            return self.reply("ok")
        if self.path != PATH.split("#")[0]:
            return self.send_error(404)
        super().do_GET()

    def do_OPTIONS(self):
        self.server.calls.append(("OPTIONS", self.path))
        self.send_response(204)
        self.send_header("Access-Control-Allow-Methods", "POST")
        self.send_header("Access-Control-Allow-Headers", "X-Chat-Mode")
        self.end_headers()

    def do_POST(self):
        self.server.calls.append(("POST", self.path))
        if self.path.startswith("/ask/") and self.headers.get("X-Chat-Mode") != "qa":
            return self.send_error(400)
        super().do_POST()

    def reply(self, text):
        if self.path == PATH.split("#")[0]:
            ui = self.server.ui
            # Chromium classifies the preload as 'other'. The app needs the redirected
            # configuration and handles the expected CORS failure of an optional service.
            extra = f"""<link rel="preload" as="fetch" crossorigin href="{ui.answers}/theme">
              <script>
                const boot = Promise.all([
                  fetch("{ui.assets}/intranet-only?trace=private-value").then(r=>r.text()),
                  fetch("{ui.assets}/optional").then(()=>"unexpected", ()=>"denied")
                ]);
              </script>"""
            # The application need not have a <main> landmark.
            start = "<main " if "<main " in text else '<div role="region"'
            text = text.replace(start, extra + start, 1)
            text = text.replace("create.onclick=async()=>{", """create.onclick=async()=>{
              if (location.hash!=="#/home" || (await boot).join()!=="ok,denied") return;""")
            text = text.replace('fetch("/new"', f'fetch("{ui.create}/new"')
            text = text.replace('fetch("/ask/"', f'fetch("{ui.answers}/ask/"')
            text = text.replace('body:query.value', 'headers:{"X-Chat-Mode":"qa"},body:query.value')
        super().reply(text)


@unittest.skipUnless(os.environ.get("NASUS_PERSONAL_CHROMIUM"), "Requires local Chromium.")
class MultiOriginExWeb(unittest.TestCase):
    handler = ExWeb
    ui_agent = False
    ui_vision = False
    ui_screenshot = False
    ui_controller_id = "a"
    environment = ENVIRONMENT
    title = "Ex-Web 普通对话与知识问答 · P24"

    def setUp(self):
        self.f = test_delegate_flow.DelegationTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.addCleanup(self.f.service.logins.close)
        self.set_up_servers()

    def set_up_servers(self):
        self.chats = {}
        self.ui, self.api, self.answers, self.assets = [self.server() for _ in range(4)]
        for server in (self.ui, self.api, self.answers, self.assets):
            server.ui = self.ui
        self.ui.assets = self.assets.origin
        self.ui.create = self.api.origin
        self.ui.answers = self.answers.origin
        self.url = self.ui.origin + PATH

    def server(self):
        server = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), self.handler))
        server.origin = f"http://127.0.0.1:{server.server_port}"
        server.chats = self.chats
        server.calls = []
        worker = Thread(target=server.serve_forever, args=(0.03,), daemon=True)
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(server.shutdown)
        return server

    def start(self, *, login=False):
        f = self.f
        identifier = ""
        if login:
            self.enterContext(patch.object(cycle_login, "_HEADLESS", True))
            manager = f.service.logins
            url = self.ui.origin + "/welcome"
            state = manager.command(f.pid, "open", url)
            deadline = monotonic() + 20
            while state["state"] == "opening" and monotonic() < deadline:
                sleep(.05)
                state = manager.command(f.pid, "status", url)
            self.assertEqual(state["state"], "pending", state)
            identifier = state["login_id"]
            self.assertEqual(manager.command(f.pid, "confirm", url, identifier)["state"], "ready")
        chat = agent_service.AgentService(f.ws).dispatch(new_id(), agent_store.Start(
            project="配送", message="请帮我全程测试以下需求。\n" + original.BRIEF), project=f.pid)
        self.chat_id = chat["id"]
        with f.ws.transaction() as db:
            proposal = agent_store.detail(db, chat["id"])["messages"][1]["test_proposal"]
        link = dict(task_id=chat["id"], turn_id=chat["turn_id"])
        command = cycle_store.Delegate(**proposal, chat=link, url=self.url, login_id=identifier,
                                       title=self.title, environment=self.environment, ui_agent=self.ui_agent,
                                       authorized=True, browser_authorized=True, allow_writes=True,
                                       prepare_sessions=True, ui_vision=self.ui_vision,
                                       ui_screenshot=self.ui_screenshot,
                                       **({"ui_controller_id": self.ui_controller_id}
                                          if self.ui_vision or self.ui_screenshot else {}))
        f.id = f.service.dispatch(f.pid, command, new_id())["id"]

    def run_cycle(self, expected):
        self.assertTrue(self.f.service.run_next())
        detail = self.f.read()
        self.assertFalse(self.f.service.run_next())
        run = detail["runs"][-1]
        self.assertEqual(detail["status"], expected, [r["summary"] for r in run["results"]])
        return detail

    def complete(self):
        detail = self.run_cycle("awaiting_signoff")
        f = self.f
        self.assertEqual(detail["entry_path"], PATH)
        self.assertEqual(detail["delegation"]["requirement"], original.BRIEF)
        self.assertEqual(detail["delegation"]["clarification_rounds"], 0)
        self.assertEqual(f.calls, ["review"])
        self.assertFalse(f.decision_calls)
        self.assertEqual(sorted(self.chats.values()), [ORDINARY, KNOWLEDGE])
        run, = detail["runs"]
        self.assertFalse(detail.get("browser_origins") or detail.get("can_authorize_origins"))
        self.assertFalse(any(row.get("network") for row in run["results"]))
        report = run["report"]
        self.assertTrue(report["eligible"])
        self.assertEqual((report["passed"], report["failed"], report["unverified"]), (2, 0, 0))
        self.assertEqual([row["status"] for row in report["coverage"]], ["passed", "passed"])
        self.assertFalse(detail["signature"])
        self.assertNotIn("private-value", str(detail))
        self.assertNotIn("intranet-only", str(detail))
        self.assertTrue(all(key not in report["markdown"] for key in self.chats))
        results = {result["case_id"]: result for result in run["results"]}
        expected = [(6, "巴黎", "法国"), (8, "木星", "行星")]
        for case, (count, reply, title) in zip(detail["cases"], expected, strict=True):
            steps = results[case["case_id"]]["steps"]
            self.assertEqual(len(steps), count)
            self.assertTrue(all(step["status"] == "passed" for step in steps))
            self.assertEqual([step["action"] for step in steps[-3:]],
                             ["expect_reply", "expect_changed", "expect_text"])
            self.assertEqual((case["steps"][-3]["value"], case["steps"][-1]["value"]), (reply, title))
        with f.ws.transaction() as db:
            events = cycle_events.events(db, f.id, limit=1000)
            message = agent_store.detail(db, self.chat_id)["messages"][1]
        self.assertIn("通过 2/2", message["content"])
        started = [e["label"] for e in events if e["kind"] == "activity.started"]
        for stage in ("需求质量与风险评估", "测试点设计与历史复用"):
            self.assertLessEqual(started.count(stage), 1)
        self.assertEqual(sum(e["kind"] == "report.created" for e in events), 1)
        for phase in ("入口加载", "会话准备", "业务操作"):
            self.assertTrue(any(phase in e["text"] for e in events if e["kind"] == "progress"))
        self.assertNotIn("private-value", str(events))
        self.assertNotIn("intranet-only", str(events))
        return detail

    def exercise(self, login):
        launch = browser_runtime.launch
        self.requests = []

        def observe(request):
            if request.url == self.answers.origin + "/theme":
                self.requests.append(("preload", request.resource_type))
            if request.url.startswith(self.assets.origin + "/intranet-only?"):
                self.requests.append(("config", request.resource_type))

        async def observed_launch(*args, **kwargs):
            opened = await launch(*args, **kwargs)
            opened.page.on("request", observe)
            return opened

        with patch.object(browser_runtime, "launch", observed_launch):
            self.start(login=login)
            detail = self.complete()
        self.assertEqual(bool(detail.get("login_required")), login)
        self.assertIn(("config", "fetch"), self.requests)
        self.assertIn(("preload", "other"), self.requests)
        self.assertIn(("GET", "/theme"), self.answers.calls)
        self.assertIn(("GET", "/config"), self.assets.calls)
        self.assertIn(("GET", "/optional"), self.assets.calls)
        self.assertEqual(self.api.calls, [("POST", "/new")] * 2)
        for key in self.chats:
            path = f"/ask/{key}/{self.chats[key][0][0]}"
            self.assertIn(("OPTIONS", path), self.answers.calls)
            self.assertEqual(self.answers.calls.count(("POST", path)), 1)

    def test_anonymous_native_network(self):
        self.exercise(login=False)

    def test_confirmed_native_network(self):
        self.exercise(login=True)
