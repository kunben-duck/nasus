"""Exercise real HTTP requests, durable command receipts and the project API together."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import tempfile
from threading import Event, Thread
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from apps.api.app.personal import cycle_service
from apps.api.app.personal.api import create_app
from apps.api.app.personal.design import Case
from apps.api.app.personal.storage import Workspace, insert_case, new_id, project_id


class Target(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.calls.append((self.command, self.path))
        if self.path == "/wait":
            self.server.started.set()
            self.server.finish.wait(5)
        if self.path == "/drift":
            self.server.build = "changed"
        payload = json.dumps({"build": self.server.build,
                              "ok": self.path != "/feature" or self.server.fixed}).encode()
        if self.path == "/invalid" and self.server.build in self.server.invalid_builds:
            payload = b"{"
        self.send_response(503 if self.path == "/unavailable" else 200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(payload)

    do_POST = do_GET

    def log_message(self, *args):
        pass


class ServiceTests(unittest.TestCase):
    def setUp(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ws = Workspace(home)
        self.worker = cycle_service.CycleService(self.ws)
        self.qa = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), Target))
        self.qa.build, self.qa.calls, self.qa.fixed = "b1", [], False
        self.qa.invalid_builds = set()
        self.qa.started, self.qa.finish = Event(), Event()
        Thread(target=self.qa.serve_forever, args=(0.02,), daemon=True).start()
        self.addCleanup(self.qa.shutdown)
        self.addCleanup(self.qa.finish.set)

        with self.ws.transaction(write=True) as db:
            self.pid = project_id(db, "测试")
            for name in ("ordinary", "feature"):
                db.execute("INSERT INTO designs(id,project_id,requirement,status) VALUES(?,?,'确认结果','ready')",
                           (name, self.pid))
                db.execute("INSERT INTO points(id,design_id,title,criteria) VALUES(?,?,'返回值','[]')", (name, name))
                cid = insert_case(db, name, Case(title=name, precondition="",
                                  steps=[{"action": "读取", "expected": "返回成功"}]), number=name)
                db.execute("UPDATE revisions SET confirmed=1 WHERE case_id=?", (cid,))
        self.path = f"/local/v1/projects/{self.pid}/cycles"
        (home / "personal.html").write_text("__PERSONAL_SESSION__")
        for directory in ("fonts", "assets"):
            (home / directory).mkdir()
        origin = "http://127.0.0.1:17658"
        self.client = TestClient(create_app(self.ws, home, origin), base_url=origin)
        self.addCleanup(self.client.close)
        self.client.headers["X-Personal-Session"] = self.client.get("/").text
        self.cases = {c["number"]: c for c in self.client.get(self.path + "/cases").json()}

    def binding(self, name, path, method="GET"):
        return {k: self.cases[name][k] for k in ("case_id", "revision", "design_revision")} | {
            "steps": [dict(method=method, path=path, status=200, field="ok", expected=True)]}

    def post(self, path, command, code=200, key=None):
        res = self.client.post(path, json=command, headers={"Idempotency-Key": key or new_id()})
        self.assertEqual(res.status_code, code, res.text)
        return res.json()

    def start(self, *bindings, **changes):
        body = dict(title="功能验收", environment="本机", build="b1", auto_bug=True, auto_regress=True,
                    origin=f"http://127.0.0.1:{self.qa.server_port}", build_path="/build",
                    parallel_review=False, authorized=True, allow_writes=False, cases=list(bindings)) | changes
        initial = self.post(self.path, body, key="cycle-start")
        self.assertEqual(initial, self.post(self.path, body, key="cycle-start"))
        self.post(self.path, body | {"build": "new"}, 409, key="cycle-start")
        self.identifier = initial["id"]
        self.url = self.path + "/" + self.identifier
        self.events = "/local/v1/cycles/" + self.identifier + "/output"

    def detail(self):
        return self.client.get(self.url).json()

    def act(self, action, code=200, **fields):
        self.post(self.url + "/actions", dict(action=action, revision=self.detail()["revision"], **fields), code)

    def run_once(self, expected):
        self.assertTrue(self.worker.run_next())
        detail = self.detail()
        self.assertEqual(detail["status"], expected, detail["runs"][-1]["error"])
        return detail

    def ui_binding(self, name="feature"):
        return self.binding(name, "/") | {"steps": [
            dict(method="UI", action="open", path="/page?sample=demo"),
            dict(method="UI", action="fill", selector="#title", value="private-test-input"),
            dict(method="UI", action="click", selector="#save"),
            dict(method="UI", action="expect_text", selector="#result", value="已保存"),
        ]}

    def test_browser_plan_requires_consent_and_validates_whole_scope_before_queueing(self):
        plan = self.ui_binding()
        body = dict(title="浏览器", environment="本机", build="b1", auto_bug=True, auto_regress=False,
                    origin=f"http://127.0.0.1:{self.qa.server_port}", parallel_review=False,
                    authorized=True, allow_writes=False, cases=[plan])
        self.assertIn("浏览器", self.post(self.path, body, 409)["message"])
        first, fill, click, assertion = plan["steps"]
        invalid = [
            [first, click], [click, assertion], [first, dict(action="click", method="GET"), assertion],
            [first, dict(method="GET", path="/page", status=200), assertion],
            [first, click | {"selector": ""}, assertion],
            [first, fill | {"selector": "#password"}, assertion],
            [first, fill | {"value": "password=private-test-input"}, assertion],
            [first | {"path": "//other.invalid/form"}, assertion],
            [first, assertion | {"action": "evaluate"}],
            [first, assertion | {"selector": "css=body >> #title"}],
            [first, *([click] * 23), assertion],
            [dict(method="GET", path="/page", status=200)] * 13,
        ]
        for steps in invalid:
            bad = body | {"browser_authorized": True, "cases": [plan | {"steps": steps}]}
            self.assertNotIn("private-test-input", self.post(self.path, bad, 422)["message"])
        self.assertEqual(self.client.get(self.path).json(), [])
        self.assertEqual(self.qa.calls, [])

    def test_returned_http_cycle_needs_consent_before_browser_supplement(self):
        self.start(self.binding("ordinary", "/ordinary"))
        run = self.run_once("awaiting_signoff")["runs"][0]
        self.act("return", note="增加页面结果检查", report_id=run["report"]["id"])
        self.act("supplement", 409, note="补充浏览器", cases=[self.ui_binding()])
        self.assertEqual(len(self.detail()["cases"]), 1)
        self.act("supplement", note="补充浏览器", cases=[self.ui_binding()], browser_authorized=True)
        with patch.dict("sys.modules", {"playwright.async_api": None}):
            detail = self.run_once("blocked")
        self.assertFalse(self.worker.poll_next())
        self.assertTrue(detail["browser_authorized"])
        self.assertFalse(detail["allow_writes"])
        self.assertEqual(detail["issues"], [])
        self.assertEqual(detail["runs"][0]["report"], run["report"])
        report = detail["runs"][-1]["report"]
        self.assertEqual((report["total"], report["passed"], report["unverified"]), (2, 1, 1))
        self.assertFalse(report["eligible"])
        self.assertIn("浏览器", report["markdown"])
        self.assertNotIn("private-test-input", report["markdown"])

    def test_ui_and_http_share_a_gate_but_browser_evidence_stays_in_its_own_run(self):
        self.start(self.ui_binding(), self.binding("ordinary", "/ordinary"), browser_authorized=True)
        from apps.api.app.personal import cycle_quality, cycle_reviews, cycle_ui
        from copy import deepcopy

        def browser(origin, case, progress, *, allow_writes, frame, stopping, browser_path):
            self.assertEqual(browser_path, "")
            self.assertFalse(allow_writes)
            self.assertFalse(stopping())
            evidence = []
            for i, step in enumerate(case["steps"], 1):
                outcome = "failed" if (i == 4 and not self.qa.fixed) else "passed"
                item = dict(index=i, status=outcome, method="UI", path=cycle_ui.logical_path(step),
                            expected="检查", actual="页面结论", action=step["action"], duration_ms=10)
                evidence.append(item)
                frame(dict(step=i, result=outcome, action=step["action"], phase="after", assertion="检查完成"), None)
                progress(item)
            return dict(case_id=case["case_id"], status=outcome, summary="检查完成", steps=evidence, duration_ms=40)

        with patch("apps.api.app.personal.cycle_ui_runner.execute", side_effect=browser) as execute:
            first = self.run_once("waiting_fix")
            issue, = first["issues"]
            self.assertEqual((issue["step"], issue["state"]), (4, "open"))
            self.act("fixed", issue_id=issue["id"])
            self.qa.fixed, self.qa.build = True, "b2"
            self.assertTrue(self.worker.poll_next())
            final = self.run_once("awaiting_signoff")
            self.assertEqual(execute.call_count, 2)
        self.assertEqual(final["issues"][0]["state"], "closed")
        report = final["runs"][-1]["report"]
        self.assertTrue(report["eligible"])
        self.assertEqual(report["passed"], 2)
        rows = self.client.get(self.events).json()
        frames = [row for row in rows if row["kind"] == "browser.frame"]
        self.assertEqual(len(frames), 8)
        self.assertEqual(len({r["activity_id"] for r in frames}), 2)
        self.assertEqual(len({r["run_id"] for r in frames}), 2)
        self.assertNotIn("private-test-input", json.dumps([rows, report]))
        summary = cycle_reviews._summary(final, final["runs"][-1])
        self.assertEqual([r["mode"] for r in json.loads(summary)["cases"]], ["browser", "http"])
        self.assertNotIn("#result", summary)
        self.assertNotIn("private-test-input", summary)
        for change in ({"action": "click"}, {"path": "#other"}):
            invalid = deepcopy(final)
            invalid["runs"][-1]["results"][0]["steps"][-1].update(change)
            self.assertFalse(cycle_quality.make_report(invalid, invalid["runs"][-1])["eligible"])

    def test_browser_write_permission_requires_an_exclusive_batch(self):
        from apps.api.app.personal.cycle_execution import _batches
        cases = [self.binding("ordinary", "/ordinary"), self.ui_binding()]
        self.assertEqual(list(_batches(cases, [], False)), [cases])
        self.assertEqual(list(_batches(cases, [], True)), [[cases[0]], [cases[1]]])
        self.assertEqual(list(_batches(cases, [cases[1]["case_id"]], False)), [[cases[1]], [cases[0]]])

    def test_autonomous_regression_reuses_bug_and_signs_only_the_latest_verified_report(self):
        self.start(self.binding("ordinary", "/ordinary"), self.binding("feature", "/feature"))
        first = self.run_once("waiting_fix")
        issue, = first["issues"]
        self.assertEqual(issue["state"], "open")
        self.act("assign", issue_id=issue["id"], owner="开发")
        self.act("fixed", issue_id=issue["id"])
        self.qa.build = "b2"
        self.assertTrue(self.worker.poll_next())
        self.assertFalse(self.worker.poll_next())
        again = self.run_once("waiting_fix")
        self.assertEqual([(i["id"], i["state"]) for i in again["issues"]], [(issue["id"], "reopened")])
        self.qa.build, self.qa.fixed = "b3", True
        self.assertTrue(self.worker.poll_next())
        final = self.run_once("awaiting_signoff")
        self.assertEqual(self.qa.calls[-4:], [("GET", path) for path in ("/build", "/feature", "/ordinary", "/build")])
        self.assertEqual(final["issues"][0]["state"], "closed")
        self.assertEqual(final["runs"][0]["report"], first["runs"][0]["report"])
        last = final["runs"][-1]
        self.act("sign", 409, name="验收", note="同意", report_id=first["runs"][0]["report"]["id"])
        self.qa.build = "b4"
        self.act("sign", 409, name="验收", note="同意", report_id=last["report"]["id"])
        self.qa.build = "b3"
        self.act("return", note="补充回读", report_id=last["report"]["id"])
        current = self.detail()
        self.act("supplement", note="按原计划复验")
        completed = self.run_once("awaiting_signoff")
        run = completed["runs"][-1]
        sign = dict(action="sign", name="验收人", note="复验通过", report_id=run["report"]["id"])
        self.post(self.url + "/actions", sign | {"revision": current["revision"]}, 409)
        calls = len(self.qa.calls)
        for _ in range(2):
            self.post(self.url + "/actions", sign | {"revision": completed["revision"]}, key="cycle-final")
        self.assertEqual(len(self.qa.calls), calls + 1)
        self.assertEqual(self.detail()["status"], "released")
        self.assertIn("验收人", self.client.get(self.url + "/report?run_id=" + run["id"]).text)
        previous = self.client.get(self.url + "/report?run_id=" + last["id"]).text
        self.assertIn("补充回读", previous)
        self.assertNotIn("验收人", previous)
        self.assertEqual(self.client.get(self.url.replace(self.pid, "another")).status_code, 409)
        rows = self.client.get(self.events).json()
        self.assertEqual(len({r["run_id"] for r in rows}), 4)
        self.assertTrue({"execution.step", "issue.updated", "report.created", "release.signed"} <= {r["kind"] for r in rows})
        self.assertFalse(self.worker.run_next())

    def test_build_changes_and_environment_errors_never_issue_or_release(self):
        self.start(self.binding("ordinary", "/drift"))
        drift = self.run_once("blocked")
        self.assertFalse(self.worker.poll_next())
        self.assertFalse(drift["issues"])
        self.assertFalse(drift["runs"][0]["report"]["eligible"])
        self.act("retry")
        retry = self.run_once("blocked")
        self.assertFalse(retry["runs"][-1]["results"])
        self.assertEqual(self.qa.calls.count(("GET", "/drift")), 1)

    def test_unverified_and_unapproved_defects(self):
        self.start(self.binding("ordinary", "/unavailable"), self.binding("feature", "/feature"), auto_bug=False)
        detail = self.run_once("awaiting_issue")
        issue, = detail["issues"]
        self.assertEqual(issue["state"], "pending")
        self.assertEqual(detail["runs"][-1]["report"]["unverified"], 1)
        self.assertFalse(self.worker.poll_next())
        self.act("file", issue_id=issue["id"])
        self.assertEqual(self.detail()["status"], "waiting_fix")
        self.assertTrue(self.worker.poll_next())
        self.assertFalse(self.worker.run_next())

    def test_unverified_read_keeps_watching_through_regression_without_replaying_a_build(self):
        self.qa.invalid_builds = {"b1", "b2"}
        self.start(self.binding("ordinary", "/invalid"), self.binding("feature", "/feature"))
        first = self.run_once("waiting_fix")
        issue, = first["issues"]
        report = first["runs"][0]["report"]
        self.assertEqual((report["failed"], report["unverified"], report["eligible"]), (1, 1, False))
        self.act("sign", 409, name="验收", note="未验证", report_id=report["id"])
        self.assertTrue(self.worker.poll_next())
        self.assertIn("自动回归", self.detail()["watch_message"])
        self.assertFalse(self.worker.run_next())
        self.assertEqual(self.qa.calls.count(("GET", "/invalid")), 1)
        self.act("pause")
        self.qa.build = "b2"
        self.assertFalse(self.worker.poll_next())
        self.act("resume")
        self.assertTrue(self.worker.poll_next())
        again = self.run_once("waiting_fix")
        self.assertEqual(again["runs"][-1]["report"]["unverified"], 1)
        self.assertFalse(again["runs"][-1]["report"]["eligible"])
        self.assertEqual(again["issues"][0]["id"], issue["id"])
        self.qa.fixed, self.qa.build = True, "b3"
        self.assertTrue(self.worker.poll_next())
        final = self.run_once("awaiting_signoff")
        self.assertEqual([(r["kind"], r["build"]) for r in final["runs"]],
                         [("initial", "b1"), ("regression", "b2"), ("regression", "b3")])
        self.assertEqual(final["runs"][0]["report"], report)
        self.assertEqual(final["runs"][-1]["report"]["passed"], 2)
        self.assertEqual([(i["id"], i["state"]) for i in final["issues"]], [(issue["id"], "closed")])
        self.assertFalse(self.worker.poll_next())
        self.assertIsNone(final["signature"])

    def test_unverified_read_can_still_be_retried_explicitly_on_current_build(self):
        self.qa.invalid_builds = {"b1"}
        self.start(self.binding("ordinary", "/invalid"))
        self.run_once("waiting_fix")
        self.qa.invalid_builds.clear()
        self.act("retry")
        self.assertFalse(self.worker.poll_next())
        final = self.run_once("awaiting_signoff")
        self.assertEqual(final["runs"][-1]["kind"], "retry")
        self.assertEqual(self.qa.calls.count(("GET", "/invalid")), 2)

    def test_unverified_write_never_schedules_an_automatic_regression(self):
        self.qa.invalid_builds = {"b1"}
        self.start(self.binding("ordinary", "/invalid", "POST"), allow_writes=True)
        self.run_once("blocked")
        self.qa.build = "b2"
        self.assertFalse(self.worker.poll_next())
        self.assertFalse(self.worker.run_next())
        self.assertEqual(self.qa.calls.count(("POST", "/invalid")), 1)

    def test_pause_preserves_inflight_write_and_resume_skips_completed_case(self):
        self.start(self.binding("ordinary", "/wait", "POST"), self.binding("feature", "/next"), allow_writes=True)
        thread = Thread(target=self.worker.run_next)
        thread.start()
        self.assertTrue(self.qa.started.wait(4))
        self.assertTrue(any(r["role"] == "executor" for r in self.client.get(self.events).json()))
        self.act("pause")
        self.qa.finish.set()
        thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(self.detail()["status"], "paused")
        self.assertNotIn(("GET", "/next"), self.qa.calls)
        self.act("resume")
        detail = self.run_once("awaiting_signoff")
        self.assertEqual(len(detail["runs"][0]["results"]), 2)
        self.assertEqual(self.qa.calls.count(("POST", "/wait")), 1)

    def test_restart_does_not_replay_unknown_writes(self):
        self.start(self.binding("ordinary", "/submit", "POST"), allow_writes=True)
        with patch.object(cycle_service.cycle_execution, "execute", side_effect=SystemExit):
            with self.assertRaises(SystemExit):
                self.worker.run_next()
        self.act("pause")
        with self.ws.transaction(write=True) as db:
            cycle_service.recover(db)
            cycle_service.recover(db)
        self.assertFalse(self.worker.run_next())
        detail = self.detail()
        self.assertEqual(detail["status"], "blocked")
        self.assertEqual(detail["runs"][0]["report"]["unverified"], 1)
        self.assertFalse(self.qa.calls)
        self.assertEqual(self.client.get(self.events).json()[-1]["kind"], "activity.unknown")

    def test_exit_does_not_send_later_steps(self):
        binding = self.binding("ordinary", "/wait")
        binding["steps"].append(dict(method="POST", path="/not-sent", status=200))
        self.start(binding, allow_writes=True)
        thread = Thread(target=self.worker.run_next)
        with self.assertLogs(cycle_service.LOG, level="ERROR"):
            thread.start()
            self.assertTrue(self.qa.started.wait(4))
            self.worker.stop.set()
            self.qa.finish.set()
            thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(self.detail()["status"], "blocked")
        self.assertNotIn(("POST", "/not-sent"), self.qa.calls)

    def test_paused_monitor_rejects_late_build_and_resume_checks_again(self):
        self.start(self.binding("feature", "/feature"))
        self.run_once("waiting_fix")

        def changed(*args):
            self.act("pause")
            return "b2"

        with patch.object(cycle_service.cycle_runner, "read_build", side_effect=changed):
            self.assertTrue(self.worker.poll_next())
        self.assertFalse(self.worker.poll_next())
        self.assertEqual(self.detail()["status"], "paused")
        self.assertEqual(len(self.detail()["runs"]), 1)
        self.act("resume")
        self.qa.build = "b2"
        self.assertTrue(self.worker.poll_next())
        self.assertEqual(self.detail()["status"], "queued")

    def test_parallel_advice_cannot_override_failed_assertions(self):
        with self.ws.transaction(write=True) as db:
            db.execute("INSERT INTO models VALUES('m','分析','https://example.com/v1','test',1,'now')")
        self.start(self.binding("feature", "/feature"), parallel_review=True)
        from langchain_core.messages import AIMessage
        with patch.object(self.ws.model_keys, "get", return_value="test-key"), patch(
                "apps.api.app.personal.agent_model._complete", return_value=AIMessage(content="建议准出")) as call:
            detail = self.run_once("waiting_fix")
        self.assertEqual(call.call_count, 2)
        self.assertEqual(len(detail["runs"][0]["notes"]), 2)
        self.assertFalse(detail["runs"][0]["report"]["eligible"])
        events = self.client.get(self.events).json()
        self.assertEqual(len({e["activity_id"] for e in events if e["role"] == "analyst"}), 2)
