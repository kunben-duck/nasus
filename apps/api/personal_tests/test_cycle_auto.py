"""Address-only UI cycles, from approved case snapshots through browser evidence and release."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import tempfile
from threading import Thread
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from fastapi.testclient import TestClient

from apps.api.app.personal.api import create_app
from apps.api.app.personal.cycle_service import CycleService
from apps.api.app.personal.design import Case
from apps.api.app.personal.storage import Workspace, insert_case, new_id, project_id

real_chromium = unittest.skipUnless(os.environ.get("NASUS_PERSONAL_CHROMIUM"), "Real Chromium path not configured")


def home_case():
    return Case(title="首页", precondition="", steps=[dict(action="打开首页", expected="页面显示“配送查询”")])


def delivery_case():
    return Case(title="同城配送", precondition="", steps=[
        dict(action="在城市输入框输入“上海”", expected="城市输入框显示“上海”"),
        dict(action="点击“查询”按钮", expected="页面显示“可配送”"),
    ])


class DeliveryPage(BaseHTTPRequestHandler):
    """The second deployment changes element identities and fixes the negative result."""
    def log_message(self, *args):
        pass

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path == "/delivery/":
            self.server.visits.append(self.server.build)
            content = """<!doctype html><meta charset="utf-8"><link rel="icon" href="data:,">
                <h1>配送查询</h1>
                <label for="field-BUILD">城市</label><input id="field-BUILD">
                <button id="action-BUILD">查询</button>
                <div role="status"></div>
                <script>
                document.querySelector('button').onclick = async () => {
                  const city = document.querySelector('input').value;
                  const response = await fetch('/result?city=' + encodeURIComponent(city));
                  document.querySelector('[role=status]').textContent = await response.text();
                }
                </script>""".replace("BUILD", self.server.build)
            mime = "text/html"
        elif url.path == "/result":
            self.server.submissions.append((self.server.build, parse_qs(url.query).get("city")))
            content, mime = ("不可配送" if self.server.build == "v1" else "可配送"), "text/plain"
        else:
            self.send_error(404)
            return
        data = content.encode()
        self.send_response(200)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class AutomaticCycles(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ws = Workspace(home)
        self.worker = CycleService(self.ws)
        self.qa = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), DeliveryPage))
        self.qa.build, self.qa.visits, self.qa.submissions = "v1", [], []
        Thread(target=self.qa.serve_forever, args=(0.02,), daemon=True).start()
        self.addCleanup(self.qa.shutdown)
        self.origin = f"http://127.0.0.1:{self.qa.server_port}"

        uncertain = Case(title="待澄清", precondition="", steps=[
            dict(action="打开首页", expected="页面显示“配送查询”"),
            dict(action="按实际情况处理订单", expected="业务正常"),
        ])
        with self.ws.transaction(write=True) as db:
            self.project = project_id(db, "配送")
            other = project_id(db, "其他")
            self.ids = {}
            for name, content in (("home", home_case()), ("delivery", delivery_case()),
                                  ("uncertain", uncertain), ("draft", home_case()), ("foreign", home_case())):
                pid = other if name == "foreign" else self.project
                db.execute("INSERT INTO designs(id,project_id,requirement,status) VALUES(?,?,'配送查询','ready')",
                           (name, pid))
                db.execute("INSERT INTO points(id,design_id,title,criteria) VALUES(?,?,'城市查询','[]')", (name, name))
                self.ids[name] = insert_case(db, name, content, number=name)
                if name != "draft":
                    db.execute("UPDATE revisions SET confirmed=1 WHERE case_id=?", (self.ids[name],))
        (home / "personal.html").write_text("__PERSONAL_SESSION__")
        for folder in ("assets", "fonts"):
            (home / folder).mkdir()
        launcher = "http://127.0.0.1:17658"
        self.client = TestClient(create_app(self.ws, home, launcher), base_url=launcher)
        self.addCleanup(self.client.close)
        self.client.headers["X-Personal-Session"] = self.client.get("/").text
        self.base = f"/local/v1/projects/{self.project}/cycles"
        self.refs = {c["number"]: {k: c[k] for k in ("case_id", "revision", "design_revision")}
                     for c in self.client.get(self.base + "/cases").json()}

    def command(self, *names, **options):
        return dict(url=self.origin + "/delivery/#/lookup", authorized=True, browser_authorized=True,
                    cases=[self.refs[n] for n in names]) | options

    def create(self, body, expected=(200,), key=None):
        result = self.client.post(self.base + "/auto", headers={"Idempotency-Key": key or new_id()}, json=body)
        self.assertIn(result.status_code, expected, result.text)
        if result.status_code == 200:
            self.path = self.base + "/" + result.json()["id"]
            return result.json()["id"]

    def detail(self):
        response = self.client.get(self.path)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def action(self, action, status=200, **fields):
        command = dict(action=action, revision=self.detail()["revision"], **fields)
        result = self.client.post(self.path + "/actions", headers={"Idempotency-Key": new_id()}, json=command)
        self.assertEqual(result.status_code, status, result.text)

    def test_only_the_address_and_approved_references_are_needed_and_submission_is_idempotent(self):
        self.assertEqual(set(self.refs), {"home", "delivery", "uncertain"})
        body = self.command("delivery", "home")
        receipt = new_id()
        identifier = self.create(body, key=receipt)
        self.assertEqual(self.create(body, key=receipt), identifier)
        self.create(body | {"allow_writes": True}, expected=(409,), key=receipt)
        cycle = self.detail()
        self.assertTrue(cycle["auto_ui"] and cycle["browser_authorized"])
        self.assertEqual(cycle["origin"], self.origin)
        self.assertEqual(cycle["entry_path"], "/delivery/#/lookup")
        self.assertTrue(cycle["title"] and cycle["environment"] and cycle["build"])
        for flag in ("allow_writes", "auto_regress", "auto_bug", "model_planning", "parallel_review"):
            self.assertFalse(cycle[flag])
        self.assertEqual([c["case_id"] for c in cycle["cases"]], [r["case_id"] for r in body["cases"]])
        self.assertEqual(cycle["cases"][0]["content"], delivery_case().model_dump())
        self.assertEqual(len(self.client.get(self.base).json()), 1)
        self.assertFalse(self.qa.visits)

    def test_invalid_scope_missing_consent_and_caller_supplied_actions_never_queue(self):
        ref = self.refs["delivery"]
        for changes in (
            {"authorized": False}, {"browser_authorized": False}, {"url": "/delivery/"},
            {"cases": []}, {"cases": [ref, ref]}, {"cases": [ref | {"revision": 2}]},
            {"cases": [ref | {"design_revision": 2}]},
            {"cases": [ref | {"case_id": self.ids["draft"]}]},
            {"cases": [ref | {"case_id": self.ids["foreign"]}]},
            {"cases": [ref | {"steps": [{"method": "UI", "action": "click", "selector": "#button"}]}]},
        ):
            with self.subTest(changes=changes):
                self.create(self.command("delivery", **changes), expected=(409, 422))
        self.assertFalse(self.worker.run_next())
        self.assertFalse(self.client.get(self.base).json())
        self.assertFalse(self.qa.visits)

    def test_approval_change_before_execution_cannot_run_previous_snapshot(self):
        self.create(self.command("home"))
        self.ws.edit_case("home", self.ids["home"], 1, delivery_case(), True)
        with patch("apps.api.app.personal.cycle_ui_runner.execute") as execute:
            self.assertTrue(self.worker.run_next())
            execute.assert_not_called()
        cycle = self.detail()
        self.assertEqual(cycle["status"], "stale")
        self.assertFalse(cycle["runs"][0]["report"]["eligible"])
        self.assertEqual(cycle["cases"][0]["content"], home_case().model_dump())

    def test_approval_change_during_planning_stops_browser(self):
        from apps.api.app.personal import cycle_planning
        self.create(self.command("home"))
        prepare = cycle_planning.prepare

        def update(*args):
            result = prepare(*args)
            self.ws.edit_case("home", self.ids["home"], 1, delivery_case(), True)
            return result

        with patch.object(cycle_planning, "prepare", side_effect=update), \
                patch("apps.api.app.personal.cycle_ui_runner.execute") as execute:
            self.assertTrue(self.worker.run_next())
            execute.assert_not_called()
        cycle = self.detail()
        self.assertEqual(cycle["status"], "stale")
        self.assertFalse(cycle["runs"][0]["report"]["eligible"])

    def test_optional_probe_binds_build_before_browser_and_checks_it_after_execution(self):
        self.create(self.command("uncertain", build_path="/version", auto_regress=True))
        with patch("apps.api.app.personal.cycle_runner.read_build", side_effect=["v1", "v2"]) as probe:
            self.assertTrue(self.worker.run_next())
        self.assertEqual(probe.call_count, 2)
        cycle = self.detail()
        self.assertEqual((cycle["build"], cycle["runs"][0]["build"]), ("v1", "v1"))
        self.assertTrue(cycle["runs"][0]["error"])
        self.assertFalse(cycle["runs"][0]["report"]["eligible"])

    def test_unclear_later_step_prevents_partial_execution_bug_and_release(self):
        self.create(self.command("uncertain", auto_bug=True))
        with patch("apps.api.app.personal.cycle_ui_runner.execute") as execute:
            self.assertTrue(self.worker.run_next())
            execute.assert_not_called()
        cycle = self.detail()
        run = cycle["runs"][0]
        self.assertEqual(cycle["status"], "blocked")
        self.assertEqual(cycle["cases"][0]["steps"], [])
        self.assertTrue(cycle["cases"][0]["plan_error"])
        self.assertEqual(run["results"][0]["status"], "unverified")
        self.assertEqual(run["report"]["unverified"], 1)
        self.assertFalse(run["report"]["eligible"])
        self.assertFalse(cycle["issues"])
        self.action("sign", 409, report_id=run["report"]["id"], name="验收", note="未验证")
        self.assertFalse(self.detail()["signature"])
        self.assertFalse(self.qa.visits)

    @real_chromium
    def test_returned_cycle_supplement_requires_consent_and_runs_both_approved_cases(self):
        self.qa.build = "v2"
        self.create(self.command("home"))
        self.assertTrue(self.worker.run_next())
        initial = self.detail()["runs"][0]["report"]
        self.action("return", report_id=initial["id"], note="补充城市配送")
        more = dict(note="补充城市配送", auto_cases=[self.refs["delivery"]])
        self.action("supplement", 409, **more)
        self.assertFalse(self.worker.run_next())
        self.action("supplement", browser_authorized=True, **more)
        self.assertTrue(self.worker.run_next())
        cycle = self.detail()
        self.assertEqual(cycle["runs"][0]["report"], initial)
        latest = cycle["runs"][-1]
        self.assertEqual(latest["kind"], "supplement")
        self.assertEqual(latest["report"]["passed"], 2, latest["results"])
        self.assertTrue(latest["report"]["eligible"])
        self.assertEqual(self.qa.submissions, [("v2", ["上海"])])

    @real_chromium
    def test_real_chromium_rediscovers_controls_after_deployment_without_replaying_actions(self):
        body = self.command("delivery", auto_bug=True, build="v1")
        key = new_id()
        identifier = self.create(body, key=key)
        self.assertTrue(self.worker.run_next())
        first = self.detail()
        self.assertEqual(self.qa.submissions, [("v1", ["上海"])])
        self.assertEqual(first["status"], "waiting_fix", first["runs"][0]["results"])
        case = first["cases"][0]
        self.assertEqual(case["plan_source"], "local")
        self.assertEqual([s["action"] for s in case["steps"]],
                         ["open", "fill", "expect_value", "click", "expect_text"])
        self.assertEqual([s["source_step"] for s in case["steps"]], [0, 1, 1, 2, 2])
        self.assertTrue(all(s["auto"] for s in case["steps"]))
        bug, = first["issues"]
        self.assertEqual((bug["step"], bug["state"]), (5, "open"))
        self.assertFalse(first["runs"][0]["report"]["eligible"])
        self.action("fixed", issue_id=bug["id"])
        self.qa.build = "v2"
        self.action("regress", build="v2")
        self.assertTrue(self.worker.run_next())
        final = self.detail()
        self.assertEqual(final["status"], "awaiting_signoff", final["runs"][-1]["results"])
        self.assertEqual(final["cases"][0]["steps"], case["steps"])
        self.assertEqual(final["runs"][0]["report"], first["runs"][0]["report"])
        self.assertEqual([(i["id"], i["state"]) for i in final["issues"]], [(bug["id"], "closed")])
        self.assertTrue(final["runs"][-1]["report"]["eligible"])
        self.assertFalse(final["signature"])
        self.action("sign", 409, report_id=first["runs"][0]["report"]["id"], name="验收", note="旧版")
        self.action("sign", report_id=final["runs"][-1]["report"]["id"], name="验收", note="已核对")
        events = self.client.get(f"/local/v1/cycles/{identifier}/output?limit=500").json()
        for run in final["runs"]:
            items = [e for e in events if e["run_id"] == run["id"]]
            plans = {e["activity_id"] for e in items if e["role"] == "analyst" and e["kind"] == "activity.completed"}
            browser, = [e for e in items if e["role"] == "browser" and e["kind"] == "activity.dependencies"]
            self.assertTrue(plans.intersection(json.loads(browser["detail"])["requires"]))
            self.assertTrue(any(e["kind"] == "browser.frame" and json.loads(e["detail"])["has_image"]
                                for e in items))
            steps = [json.loads(e["detail"]) for e in items if e["kind"] == "execution.step"]
            self.assertEqual([s["source_step"] for s in steps], [0, 1, 1, 2, 2])
        self.assertEqual(self.create(body, key=key), identifier)
        self.assertFalse(self.worker.run_next())
        self.assertEqual(self.qa.visits, ["v1", "v2"])
        self.assertEqual(self.qa.submissions, [("v1", ["上海"]), ("v2", ["上海"])])
