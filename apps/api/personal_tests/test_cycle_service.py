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
        self.act("file", issue_id=issue["id"])
        self.assertEqual(self.detail()["status"], "blocked")
        self.assertFalse(self.worker.poll_next())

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
