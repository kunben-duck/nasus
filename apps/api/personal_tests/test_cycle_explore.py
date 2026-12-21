"""Business-only requests through delegation, real browser execution and the release gate."""
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from threading import Thread
import unittest
from unittest.mock import patch

from apps.api.app.personal import cycle_perception, cycle_quality, cycle_ui_runner, delegate_store
from apps.api.app.personal.storage import Conflict, new_id
from apps.api.personal_tests import test_delegate_flow as fixture

SOURCE = "查询订单 A1001 的状态，应显示“已发货”。"
FORM = """<label>订单编号<input></label>
<button onclick="fetch('/search?order='+document.querySelector('input').value)
 .then(r=>r.text()).then(t=>document.querySelector('output').innerText=t)">搜索</button><output></output>"""


def answer(phase, user, data):
    if phase == "analysis":
        data.update(criteria=[SOURCE])
    elif phase == "planning":
        data.update(points=[dict(title="订单状态", source=SOURCE)])
    elif phase == "generation":
        data.update(items=[dict(number=1, cases=[dict(title="订单状态查询", precondition="", steps=[
            dict(action="查询订单 A1001 的状态", expected="应显示“已发货”")])])])


class Options(unittest.TestCase):
    def test_receipts_distinguish_exploration_and_each_optional_permission(self):
        f = fixture.DelegationTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        with self.assertRaises(Conflict):
            f.start(visual_assist=True)
        with self.assertRaises(Conflict):
            f.start(explore=True, browser_authorized=False)
        key = new_id()
        self.assertEqual(f.start(key), f.start(key, explore=False, visual_assist=False))
        with self.assertRaises(Conflict):
            f.start(key, explore=True)
        key = new_id()
        f.start(key, explore=True, visual_assist=True)
        with self.assertRaises(Conflict):
            f.start(key, explore=True)
        with f.ws.transaction() as db:
            template = delegate_store.defaults(db, f.pid)
        self.assertTrue(template["explore"])
        self.assertNotIn("visual_assist", template)


@unittest.skipUnless(os.environ.get("NASUS_PERSONAL_CHROMIUM"), "Requires a local Chromium")
class Exploration(unittest.TestCase):
    def setUp(self):
        f = self.f = fixture.DelegationTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        with f.ws.transaction(write=True) as db:
            db.execute("UPDATE designs SET requirement=? WHERE id='req'", (SOURCE,))
        f.hook = answer
        visits = self.visits = []
        pages = self.pages = {"/": '<nav><a href="/orders">订单管理</a></nav>',
                              "/orders": FORM, "/search?order=A1001": "已发货"}

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                visits.append((self.command, self.path))
                self.send_response(503 if self.command == "POST" else (200 if self.path in pages else 404))
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(pages.get(self.path, "").encode())

            do_POST = do_GET

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        Thread(target=server.serve_forever, args=(.04,), daemon=True).start()
        self.addCleanup(server.shutdown)
        self.url = f"http://127.0.0.1:{server.server_port}/"

    def test_reobserve_before_click_and_gate_verifies_history(self):
        resolve = cycle_perception.resolve
        stale = [True]

        async def transient(page, origin, selected):
            if selected.role == "textbox" and stale:
                stale.pop()
                raise cycle_ui_runner._Unavailable("控件正在刷新")
            return await resolve(page, origin, selected)

        self.f.start(explore=True, url=self.url)
        with patch.object(cycle_perception, "resolve", side_effect=transient):
            d = self.f.run_once("awaiting_signoff")
        run = d["runs"][0]
        result = run["results"][0]
        self.assertEqual(result["route"], ["订单管理"])
        self.assertIn("浏览器探索路径", run["report"]["markdown"])
        self.assertIn("订单编号 → 搜索", run["report"]["markdown"])
        self.assertTrue(any(e["phase"] == "recover" for e in result["exploration"]))
        self.assertEqual(self.visits.count(("GET", "/search?order=A1001")), 1)
        for phase in ("verify", "match"):
            copy = deepcopy(run)
            trace = copy["results"][0]["exploration"]
            trace.pop(next(i for i, e in enumerate(trace) if e["phase"] == phase))
            self.assertEqual(cycle_quality.make_report(d, copy)["unverified"], 1)
        self.f.action("return", note="再次验证", report_id=run["report"]["id"])
        self.f.action("supplement", note="核对路径", browser_authorized=True)
        fresh = self.f.run_once("awaiting_signoff")
        self.assertIn("上轮成功", str(fresh["runs"][-1]["results"][0]["exploration"]))
        self.assertEqual(self.visits.count(("GET", "/search?order=A1001")), 2)

    def test_search_cannot_write_even_when_test_can(self):
        self.pages["/orders"] = "<script>fetch('/unexpected',{method:'POST'})</script>" + FORM
        self.f.start(explore=True, url=self.url, allow_writes=True)
        d = self.f.run_once("blocked")
        self.assertFalse(d["issues"])
        self.assertIn("探索入口时页面尝试写入", d["runs"][0]["results"][0]["summary"])
        self.assertFalse(any(method == "POST" for method, _ in self.visits))

    def test_conflicting_controls_stop_before_input(self):
        self.pages["/orders"] = '<label>订单号<input></label>' + FORM
        self.f.start(explore=True, url=self.url)
        d = self.f.run_once("blocked")
        self.assertFalse(d["issues"])
        self.assertIn("多个", d["runs"][0]["results"][0]["summary"])
        self.assertFalse(any(path.startswith("/search") for _, path in self.visits))

    def test_below_fold_form_and_existing_result_are_not_a_fresh_pass(self):
        self.pages["/orders"] = '<div style="height:900px"></div><p>已发货</p>' + FORM.replace(
            ".innerText=t", ".innerText='未发货'")
        self.f.start(explore=True, url=self.url)
        d = self.f.run_once("blocked")
        result = d["runs"][0]["results"][0]
        self.assertIn("向下查看", str(result["exploration"]))
        self.assertIn("操作前页面已包含", result["summary"])
        self.assertFalse(d["issues"])
        self.assertEqual(self.visits.count(("GET", "/search?order=A1001")), 1)

    def test_uncertain_mutation_is_not_replayed_and_never_opens_a_bug(self):
        self.pages["/orders"] = FORM.replace(".value)", ".value,{method:'POST'})")
        self.f.start(explore=True, url=self.url, allow_writes=True)
        d = self.f.run_once("blocked")
        self.assertFalse(d["issues"])
        self.assertEqual(self.visits.count(("GET", "/orders")), 1)
        self.assertEqual(self.visits.count(("POST", "/search?order=A1001")), 1)
        self.assertEqual(d["runs"][0]["report"]["unverified"], 1)
