"""End-to-end multi-origin Ex-Web cycles using local HTTP servers and a real Chromium."""
from http.server import ThreadingHTTPServer
import os
from threading import Thread
from time import monotonic, sleep
import unittest
from unittest.mock import patch

from apps.api.app.personal import agent_service, agent_store, cycle_events, cycle_login, cycle_store
from apps.api.app.personal.storage import Conflict, new_id
from apps.api.personal_tests import test_delegate_flow, test_p19_dialogue as original

PATH = "/eureka/aiassistant/#/home"
ENVIRONMENT = "Ex-Web 多服务本地模拟 · 离线模型响应 · Playwright + Chromium"
ORDINARY = [("false", "法国的首都是哪座城市？请只回答中文城市名")]
KNOWLEDGE = [("true", "太阳系中最大的行星是哪一颗？请只回答中文名称")]


class ExWeb(original.ChatPage):
    """Split the two original flows across a UI, two APIs and optional assets."""
    def end_headers(self):
        self.send_header("Access-Control-Allow-Origin", self.server.ui.origin)
        super().end_headers()

    def do_GET(self):
        self.server.calls.append(("GET", self.path))
        if self.path == "/welcome":
            return self.reply('<!doctype html><link rel=icon href="data:,">Ready')
        if self.path.startswith("/intranet-only.js"):
            self.send_response(200)
            self.send_header("Content-Type", "application/javascript")
            self.end_headers()
            self.wfile.write(b"window.ready = true;")
            return
        if self.path != PATH.split("#")[0]:
            return self.send_error(404)
        super().do_GET()

    def do_POST(self):
        self.server.calls.append(("POST", self.path))
        super().do_POST()

    def reply(self, text):
        if self.path == PATH.split("#")[0]:
            ui = self.server.ui
            extra = ""
            if ui.boot:
                extra += f'<script src="{ui.boot}/intranet-only.js?trace=private-value"></script>'
            if ui.assets:
                extra += f"""<img src="{ui.assets}/intranet-only.png?trace=private-value">
                    <style>@font-face {{font-family:qa;src:url("{ui.assets}/qa.woff2")}}</style>
                    <span style="font-family:qa">QA</span>"""
            text = text.replace("<main ", extra + "<main ")
            text = text.replace('fetch("/new"', f'fetch("{ui.create}/new"')
            endpoint = f'(choice.getAttribute("aria-pressed")==="true"?"{ui.agent}":"{ui.chat}")'
            text = text.replace('fetch("/ask/"', 'fetch(' + endpoint + '+"/ask/"')
            text += '<script>if(location.hash!=="#/home") document.querySelector("main").remove()</script>'
        super().reply(text)


@unittest.skipUnless(os.environ.get("NASUS_PERSONAL_CHROMIUM"), "Requires local Chromium.")
class MultiOriginExWeb(unittest.TestCase):
    def setUp(self):
        self.f = test_delegate_flow.DelegationTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        self.addCleanup(self.f.service.logins.close)
        self.chats = {}
        self.ui, self.api, self.answers, self.assets = [self.server() for _ in range(4)]
        for server in (self.ui, self.api, self.answers, self.assets):
            server.ui = self.ui
        self.ui.boot = self.ui.assets = ""
        self.ui.create = self.ui.chat = self.ui.agent = self.api.origin
        self.url = self.ui.origin + PATH

    def server(self):
        server = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), ExWeb))
        server.origin = f"http://127.0.0.1:{server.server_port}"
        server.chats = self.chats
        server.calls = []
        worker = Thread(target=server.serve_forever, args=(0.03,), daemon=True)
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(server.shutdown)
        return server

    def start(self, *, login=False, origins=()):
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
                                       title="Ex-Web 普通对话与知识问答 · P23", environment=ENVIRONMENT,
                                       authorized=True, browser_authorized=True, allow_writes=True,
                                       prepare_sessions=True, browser_origins=list(origins))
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
        self.assertEqual(sorted(filter(None, self.chats.values())), [ORDINARY, KNOWLEDGE])
        run = detail["runs"][-1]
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
        self.assertEqual(sum(e["kind"] == "report.created" for e in events), len(detail["runs"]))
        for phase in ("入口加载", "会话准备", "业务操作"):
            self.assertTrue(any(phase in e["text"] for e in events if e["kind"] == "progress"))
        self.assertNotIn("private-value", str(events))
        self.assertNotIn("intranet-only", str(events))
        return detail

    def resume(self, blocked, origin, *, repeat):
        f = self.f
        self.assertTrue(blocked["can_authorize_origins"])
        self.assertEqual(blocked["pending_origins"], [origin])
        self.assertEqual(blocked["origin_confirm_repeat"], repeat)
        self.assertIn(origin, blocked["runs"][0]["report"]["markdown"])
        with self.assertRaises(Conflict):
            f.action("authorize_origins", browser_origins=[self.assets.origin], confirm_repeat=repeat)
        if repeat:
            with self.assertRaises(Conflict):
                f.action("authorize_origins", browser_origins=[origin])
        command = cycle_store.Action(revision=blocked["revision"], action="authorize_origins",
                                     browser_origins=[origin], confirm_repeat=repeat)
        request = (f.pid, command, new_id(), f.id)
        f.service.dispatch(*request)
        detail = self.complete()
        self.assertEqual(detail["delegation"]["acceptance"], blocked["delegation"]["acceptance"])
        self.assertEqual(detail["cases"], blocked["cases"])
        first, second = detail["runs"]
        self.assertEqual(first["report"], blocked["runs"][0]["report"])
        self.assertEqual(second["network_source_run"], first["id"])
        self.assertIn(first["id"], second["report"]["markdown"])
        self.assertIn(origin, second["report"]["markdown"])
        self.assertEqual(second["kind"], "retry")
        self.assertIn(origin, detail["browser_origins"])
        self.assertFalse(detail.get("pending_origins"))
        self.assertEqual(f.service.dispatch(*request)["id"], f.id)
        self.assertFalse(f.service.run_next())
        self.assertEqual(f.read()["revision"], detail["revision"])
        return second

    def test_anonymous_preapproved_business_services_with_optional_resources(self):
        self.ui.agent = self.ui.chat = self.answers.origin
        self.ui.assets = self.assets.origin
        self.start(origins=[self.api.origin, self.answers.origin])
        detail = self.complete()
        run, = detail["runs"]
        self.assertEqual(self.api.calls, [("POST", "/new")] * 2)
        self.assertEqual(len(self.answers.calls), 2)
        self.assertFalse(self.assets.calls)
        self.assertIn(self.assets.origin, run["report"]["markdown"])
        self.assertIn("非关键资源告警", run["report"]["markdown"])
        for result in run["results"]:
            warnings = [row for row in result["network"] if row["severity"] == "warning"]
            self.assertEqual({row["origin"] for row in warnings}, {self.assets.origin})
            self.assertEqual({row["resource_type"] for row in warnings}, {"image", "font"})

    def test_confirmed_tab_detects_session_dependency_and_resumes_both_cases(self):
        self.ui.assets = self.assets.origin
        self.start(login=True)
        blocked = self.run_cycle("blocked")
        self.assertTrue(blocked["login_required"])
        self.assertFalse(self.chats or self.api.calls or self.assets.calls)
        run, = blocked["runs"]
        self.assertEqual(run["report"]["unverified"], 2)
        for result in run["results"]:
            hit, = [row for row in result["network"] if row["severity"] == "blocked"]
            self.assertEqual((hit["step"], hit["phase"], hit["method"], hit["resource_type"]),
                             (1, "prepare", "POST", "fetch"))
            self.assertEqual(hit["origin"], self.api.origin)
            self.assertTrue(hit["grantable"])
        self.resume(blocked, self.api.origin, repeat=True)
        self.assertEqual(len(self.chats), 2)
        self.assertFalse(self.assets.calls)

    def test_confirmed_tab_only_replays_the_blocked_agent_case(self):
        self.ui.agent = self.answers.origin
        self.start(login=True, origins=[self.api.origin])
        blocked = self.run_cycle("blocked")
        self.assertEqual(sorted(filter(None, self.chats.values())), [ORDINARY])
        self.assertFalse(self.answers.calls)
        first, = blocked["runs"]
        passed, = [r for r in first["results"] if r["status"] == "passed"]
        failed, = [r for r in first["results"] if r["status"] == "unverified"]
        hit, = failed["network"]
        self.assertEqual((hit["step"], hit["phase"], hit["method"]), (5, "action", "POST"))
        second = self.resume(blocked, self.answers.origin, repeat=True)
        self.assertEqual(second["retained_case_ids"], [passed["case_id"]])
        self.assertIn(passed, second["results"])
        self.assertEqual(len(self.answers.calls), 1)
        self.assertEqual(len(self.chats), 3)  # One empty session preceded the blocked send.

    def test_early_dependency_before_any_write_needs_no_repeat_consent(self):
        self.ui.boot = self.answers.origin
        self.start(origins=[self.api.origin])
        blocked = self.run_cycle("blocked")
        self.assertFalse(self.chats or self.api.calls or self.answers.calls)
        for result in blocked["runs"][0]["results"]:
            hit, = result["network"]
            self.assertEqual((hit["step"], hit["phase"], hit["resource_type"]), (1, "open", "script"))
            self.assertTrue(result["network_replay_safe"])
        self.resume(blocked, self.answers.origin, repeat=False)
        self.assertEqual(len(self.chats), 2)
