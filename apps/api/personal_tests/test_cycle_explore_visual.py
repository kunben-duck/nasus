"""Offline analysis and real Chromium through delegation and a supplementary run."""
from http.server import ThreadingHTTPServer
from threading import Thread
import unittest
from unittest.mock import patch

from apps.api.app.personal import cycle_events, provider
from apps.api.personal_tests import test_cycle_auto as ui, test_delegate_flow as fixture

GOAL = "查询上海的配送范围，页面显示“可配送”。"


class Menus(ui.DeliveryPage):
    def do_GET(self):
        if self.path == "/":
            links = '<a href="/local">配送范围</a><a href="/other">配送中心</a>'
        elif self.path in ("/local", "/other"):
            self.server.routes.append(self.path)
            links = '<a href="/delivery/">配送查询</a><a href="/services">配送服务</a>'
        else:
            return super().do_GET()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(f'<nav>{links}</nav>'.encode())


def business_case(phase, user, data):
    if phase == "analysis":
        data.update(criteria=[GOAL])
    elif phase == "planning":
        data.update(points=[dict(title="配送范围查询", source=GOAL)])
    elif phase == "generation":
        data["items"][0]["cases"][0].update(steps=[dict(action="查询上海的配送范围", expected="页面显示“可配送”")])


@ui.real_chromium
class VisualDelegation(unittest.TestCase):
    def test_unknown_response_falls_back_and_only_new_run_renews_budget(self):
        site = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), Menus))
        site.build, site.visits, site.submissions, site.routes = "v2", [], [], []
        Thread(target=site.serve_forever, args=(0.02,), daemon=True).start()
        self.addCleanup(site.shutdown)
        f = fixture.DelegationTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        f.hook = business_case
        with f.ws.transaction(write=True) as db:
            db.execute("UPDATE designs SET requirement=? WHERE id='req'", (GOAL,))

        visual = []

        def respond(url, key, body, on_delta=None):
            content = body["messages"][1]["content"]
            if not isinstance(content, list):
                return f.reply(url, key, body, on_delta)
            # The budget must be durable before any billable I/O.
            run = f.read()["runs"][-1]
            visual.append((body["model"], run["visual_attempts"]))
            if len(visual) == 1:
                raise provider.ModelError("offline", unknown=True)
            text = '{"choice":2}'
            on_delta(text)
            return dict(choices=[dict(message=dict(role="assistant", content=text), finish_reason="stop")])

        self.enterContext(patch.object(provider, "post_chat", side_effect=respond))
        f.start(url=f"http://127.0.0.1:{site.server_port}/", explore=True, visual_assist=True)
        first = f.run_once("awaiting_signoff")["runs"][-1]
        attempt = ("analyst", [first["results"][0]["case_id"]])
        self.assertEqual(visual, [attempt])
        self.assertEqual(site.routes, ["/local"])
        log = first["results"][0]["exploration"]
        self.assertEqual([row["count"] for row in log if row.get("count") and row["phase"] == "plan"], [2, 2])
        self.assertTrue(any(row["phase"] == "vision" and "未自动重发" in row["text"] for row in log))

        f.action("return", note="再次验证", report_id=first["report"]["id"])
        f.action("supplement", note="复测", browser_authorized=True)
        final = f.run_once("awaiting_signoff")
        self.assertEqual(visual, [attempt, attempt])
        self.assertEqual(site.routes, ["/local", "/other"])
        self.assertEqual(site.submissions, [("v2", ["上海"])] * 2)
        self.assertFalse(final["signature"])
        with f.ws.transaction() as db:
            events = cycle_events.events(db, f.id, limit=1000)
        self.assertEqual([e["run_id"] for e in events if e["kind"] == "browser.explore"
                          and "布局示意图" in e["text"]], [run["id"] for run in final["runs"]])
