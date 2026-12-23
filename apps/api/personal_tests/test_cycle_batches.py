"""P12: durable consent, dependency-aware scheduling and independent current reports."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import sqlite3
from threading import Event
import time
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from apps.api.app.personal import cycle_batches as batches, cycle_service, cycle_store as store, provider
from apps.api.app.personal.api import create_app
from apps.api.app.personal.storage import Conflict, Workspace, new_id
from apps.api.personal_tests import test_delegate_flow as fixture


def pin(name, priority="normal", *dependencies):
    return dict(design_id=name, design_revision=1, priority=priority, depends_on=list(dependencies))


class BatchTests(unittest.TestCase):
    def setUp(self):
        self.f = f = fixture.DelegationTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.ws, self.service, self.project = f.ws, f.service, f.pid
        with self.ws.transaction(write=True) as db:
            for name in ("b", "c", "d", "foreign"):
                db.execute("INSERT INTO designs(id,project_id,status,requirement) VALUES(?,?,'draft',?)",
                           (name, f.other if name == "foreign" else self.project, fixture.SOURCE))

    def command(self, *pins, **options):
        params = dict(requirements=list(pins or (pin("req"), pin("b"))),
                      url="http://127.0.0.1:8181/qa", authorized=True, browser_authorized=True)
        return batches.Batch(**(params | options))

    def start(self, *pins, **options):
        self.bid = self.service.dispatch(self.project, self.command(*pins, **options), new_id())["id"]
        return self.detail()["items"]

    def detail(self):
        with self.ws.transaction() as db:
            return batches.detail(db, self.project, self.bid)

    def child(self, row):
        with self.ws.transaction() as db:
            return store.get(db, self.project, row["cycle_id"])

    def action(self, row, action, **fields):
        cycle = self.child(row)
        command = store.Action(revision=cycle["revision"], action=action, **fields)
        self.service.dispatch(self.project, command, new_id(), cycle["id"])

    def test_invalid_late_pin_and_graph_roll_back_the_entire_authorization(self):
        invalid = [
            self.command(authorized=False), self.command(browser_authorized=False),
            self.command(pin("b"), pin("foreign")), self.command(pin("b"), pin("req") | {"design_revision": 2}),
            self.command(pin("b"), pin("b")), self.command(pin("b"), pin("req", "high", "foreign")),
            self.command(pin("b", "low", "req"), pin("req", "normal", "b")),
            self.command(pin("b"), pin("req", "low", "b", "b")),
            self.command(pin("req"), pin("b", "high", "b")),
        ]
        for command in invalid:
            with self.subTest(command=command), self.assertRaises(Conflict):
                self.service.dispatch(self.project, command, "same-unused-key")
        with self.ws.transaction() as db:
            self.assertEqual(store.summaries(db, self.project), [])
            self.assertEqual(batches.summaries(db, self.project), [])
        self.assertFalse(self.service.run_next())
        self.assertEqual(self.f.calls, [])

    def test_http_routes_project_isolation_and_one_receipt_for_concurrent_submissions(self):
        home = self.ws.path.parent
        (home / "personal.html").write_text("__PERSONAL_SESSION__")
        for directory in ("fonts", "assets"):
            (home / directory).mkdir()
        origin = "http://127.0.0.1:17658"
        client = TestClient(create_app(self.ws, home, origin), base_url=origin)
        self.addCleanup(client.close)
        client.headers["X-Personal-Session"] = client.get("/").text
        path = f"/local/v1/projects/{self.project}/cycles"
        url = path + "/batches"
        body = self.command(title="同一授权 <不渲染> [x](y)").model_dump()
        headers = {"Idempotency-Key": new_id()}

        def launch(_):
            response = client.post(url, json=body, headers=headers)
            self.assertEqual(response.status_code, 200, response.text)
            return response.json()["id"]

        with ThreadPoolExecutor(max_workers=3) as pool:
            ids = list(pool.map(launch, range(3)))
        self.assertEqual(len(set(ids)), 1)
        self.assertEqual(client.post(url, json=body | dict(allow_writes=True), headers=headers).status_code, 409)
        single = {k: v for k, v in body.items() if k != "requirements"} | dict(design_id="req", design_revision=1)
        self.assertEqual(client.post(path + "/delegate", json=single, headers=headers).status_code, 409)
        self.assertEqual(client.post(url, json=body | dict(requirements=[pin("req")]), headers=headers).status_code, 422)
        self.assertEqual(len(client.get(path).json()), 2)
        self.assertEqual(len(client.get(url).json()), 1)
        link = url + "/" + ids[0]
        for suffix in ("", "/report"):
            self.assertEqual(client.get(link.replace(self.project, self.f.other) + suffix).status_code, 409)
        self.assertEqual(client.get(url.replace(self.project, self.f.other)).json(), [])
        for _ in range(2):
            self.assertTrue(self.service.run_next())
        self.assertEqual(launch(None), ids[0])
        detail = client.get(link).json()
        self.assertEqual(detail["reported"], 2)
        self.assertEqual(detail["status"], "awaiting_signoff")
        self.assertNotIn("_chat", detail)
        self.assertNotIn("_login_id", str(detail))
        report = client.get(link + "/report")
        self.assertTrue(report.headers["content-type"].startswith("text/markdown"))
        self.assertEqual(report.text, detail["markdown"])
        self.assertIn("&lt;不渲染&gt;", report.text)
        self.assertNotIn("[x](y)", report.text)
        self.assertEqual(self.f.visit.call_count, 2)

    def test_priorities_propagate_through_dependencies_without_blocking_another_cycle(self):
        independent, high, middle, prerequisite = self.start(
            pin("req"), pin("b", "high", "c"), pin("c", "low", "d"), pin("d", "low"))
        def interrupt(phase, user, data):
            raise provider.ModelError("network", unknown=True)

        self.f.hook = interrupt
        self.assertTrue(self.service.run_next())
        self.assertEqual(self.child(prerequisite)["status"], "blocked")
        self.f.hook = lambda *args: None
        self.assertTrue(self.service.run_next())
        self.assertFalse(self.service.run_next())
        first = self.child(independent)
        self.assertEqual(first["status"], "awaiting_signoff")
        result = self.detail()
        self.assertEqual((result["status"], result["blocked"], result["reported"]), ("attention", 3, 1))
        self.assertEqual(result["items"][1]["waiting_on"], ["c"])
        self.assertIn("没有当前有效报告", result["markdown"])
        # A different task can run even though this batch still has queued dependants.
        standalone = store.Delegate(url="http://127.0.0.1:8181", authorized=True, browser_authorized=True,
                                    design_id="foreign", design_revision=1)
        other = self.service.dispatch(self.f.other, standalone, new_id())["id"]
        self.assertTrue(self.service.run_next())
        self.assertFalse(self.service.run_next())
        with self.ws.transaction() as db:
            self.assertEqual(store.get(db, self.f.other, other)["status"], "awaiting_signoff")
        self.action(prerequisite, "retry")
        self.service = cycle_service.CycleService(Workspace(self.ws.path.parent))
        self.enterContext(patch.object(self.service.ws.model_keys, "get", return_value="temporary-key"))
        for row in (prerequisite, middle, high):
            self.assertTrue(self.service.run_next())
            self.assertEqual(self.child(row)["status"], "awaiting_signoff")
        self.assertFalse(self.service.run_next())
        self.assertEqual(self.child(independent), first)
        self.assertEqual(self.child(high)["runs"][0]["prerequisite_reports"],
                         {"c": self.child(middle)["runs"][0]["report"]["id"]})
        self.assertEqual(self.detail()["reported"], 4)

    def test_paused_and_stale_tasks_do_not_block_siblings_or_release_dependencies(self):
        source, dependent, sibling = self.start(pin("req"), pin("b", "normal", "req"), pin("c"))
        self.action(source, "pause")
        self.assertTrue(self.service.run_next())
        self.assertFalse(self.service.run_next())
        self.assertTrue(self.child(sibling)["runs"][-1]["report"]["eligible"])
        self.action(source, "resume")
        self.assertTrue(self.service.run_next())
        with self.ws.transaction(write=True) as db:
            db.execute("UPDATE designs SET revision=revision+1 WHERE id='req'")
        self.assertFalse(self.service.run_next())
        self.assertEqual(self.child(dependent)["status"], "queued")
        result = self.detail()
        self.assertEqual(result["items"][0]["status"], "stale")
        self.assertEqual((result["reported"], result["passed"], result["unverified"]), (1, 1, 1))
        self.assertEqual(result["status"], "attention")

    def test_answer_only_resumes_the_unclear_requirement_and_signatures_remain_independent(self):
        first, second = self.start()

        def ask_once(phase, user, data):
            if phase == "analysis" and self.f.calls.count("analysis") == 1:
                data["questions"] = ["请确认返回字段。"]

        self.f.hook = ask_once
        self.assertTrue(self.service.run_next())
        original = self.child(first)
        self.assertEqual(original["delegation"]["questions"], ["请确认返回字段。"])
        self.assertTrue(self.service.run_next())
        finished = self.child(second)
        self.assertEqual(self.detail()["reported"], 1)
        self.action(first, "clarify", note="返回字段为 available。")
        self.assertTrue(self.service.run_next())
        self.assertFalse(self.service.run_next())
        self.assertEqual(self.child(second), finished)
        self.assertEqual(self.child(first)["runs"][0]["id"], original["runs"][0]["id"])
        result = self.detail()
        self.assertEqual((result["status"], result["reported"], result["blocked"]), ("awaiting_signoff", 2, 0))
        for row, status in zip(result["items"], ("awaiting_signoff", "released"), strict=True):
            self.action(row, "sign", report_id=row["report_id"], name="测试人", note="逐项核对")
            self.assertEqual(self.detail()["status"], status)
        self.assertEqual(self.f.visit.call_count, 2)

    def test_withdrawn_prerequisite_cannot_authorize_admission_after_a_model_call(self):
        first, dependent = self.start(pin("req"), pin("b", "normal", "req"))
        self.assertTrue(self.service.run_next())
        approval = self.detail()["items"][0]["report_id"]

        def withdraw(phase, user, data):
            if phase == "review":
                self.action(first, "return", report_id=approval, note="需要核对范围")

        self.f.hook = withdraw
        self.assertTrue(self.service.run_next())
        child = self.child(dependent)
        self.assertEqual(child["status"], "stale")
        self.assertIn("前置需求报告", child["stale_reason"])
        self.assertFalse(child["cases"])
        self.assertEqual(child["runs"][0]["prerequisite_reports"], {"req": approval})
        self.assertEqual(self.f.visit.call_count, 1)
        self.assertFalse(self.service.run_next())

    def test_new_prerequisite_report_does_not_replace_a_paused_runs_pins(self):
        first, dependent = self.start(pin("req"), pin("b", "normal", "req"), build="v1")
        self.assertTrue(self.service.run_next())
        old = self.detail()["items"][0]["report_id"]

        def pause(phase, user, data):
            if phase == "analysis":
                self.action(dependent, "pause")

        self.f.hook = pause
        self.assertTrue(self.service.run_next())
        self.action(first, "regress", build="v2")
        self.assertTrue(self.service.run_next())
        with self.assertRaisesRegex(Conflict, "前置需求报告"):
            self.action(dependent, "resume")
        self.assertEqual(self.detail()["items"][1]["status"], "stale")
        self.assertEqual(self.child(dependent)["runs"][0]["prerequisite_reports"], {"req": old})
        self.assertFalse(self.service.run_next())

    def test_regression_replaces_only_current_metrics_and_never_signs_a_sibling(self):
        first, second = self.start(build="v1")
        self.f.visit.return_value = ("failed", "字段不一致")
        self.assertTrue(self.service.run_next())
        self.f.visit.return_value = ("passed", "已核对")
        self.assertTrue(self.service.run_next())
        before = self.detail()
        self.assertEqual((before["failed"], before["passed"], before["open_issues"]), (1, 1, 1))
        self.action(second, "sign", report_id=before["items"][1]["report_id"], name="测试人", note="已核对")
        signed = self.child(second)
        self.action(first, "regress", build="v2")
        current = self.detail()
        self.assertEqual((current["reported"], current["unverified"], current["failed"]), (1, 1, 0))
        self.assertTrue(self.service.run_next())
        after = self.detail()
        self.assertEqual((after["regressions"], after["passed"], after["case_total"]), (1, 2, 2))
        self.assertEqual((after["closed_issues"], after["open_issues"]), (1, 0))
        self.assertTrue(after["mixed_builds"])
        self.assertEqual(after["status"], "attention")
        self.assertFalse(self.child(first)["signature"])
        self.assertEqual(self.child(second), signed)

    def test_slow_model_cannot_occupy_both_workers(self):
        slow = "等待核对配送规则。"
        with self.ws.transaction(write=True) as db:
            db.execute("UPDATE designs SET requirement=? WHERE id='req'", (slow,))
        entered, unblock = Event(), Event()

        def hold(phase, user, data):
            if phase == "analysis" and user.get("requirement") == slow:
                entered.set()
                unblock.wait(10)
                raise provider.ModelError("unknown", unknown=True)

        self.f.hook = hold
        first, second = self.start()
        self.service.start()
        try:
            self.assertTrue(entered.wait(3))
            deadline = time.monotonic() + 6
            while self.child(second)["status"] != "awaiting_signoff" and time.monotonic() < deadline:
                time.sleep(.02)
            self.assertEqual(self.child(second)["status"], "awaiting_signoff")
            self.assertEqual(self.child(first)["status"], "running")
            self.assertEqual(self.f.visit.call_count, 1)
        finally:
            unblock.set()
            self.service.close()

    def test_serial_constraints_and_overlapping_requirements(self):
        for options in ({}, dict(allow_writes=True), dict(login_id="local-login")):
            with self.subTest(options=options), patch.object(self.service.logins, "require"):
                first, second = self.start(**options)
                with self.ws.transaction(write=True) as db:
                    cycle = store.get(db, self.project, first["cycle_id"])
                    cycle.update(status="running", _active=True)
                    store.save(db, cycle)
                    self.assertIsNone(batches.next_ready(db, companion=True))
                    other = store.get(db, self.project, second["cycle_id"])
                    self.assertEqual(other["origin"], cycle["origin"])
                    self.assertEqual(other.get("_login_id"), cycle.get("_login_id"))
                    cycle["delegation"]["requirement"] = "另一项独立测试。"
                    store.save(db, cycle)
                    self.assertEqual(bool(batches.next_ready(db, companion=True)), not options)
                    for c in (cycle, other):
                        c.update(status="paused", _active=False)
                        store.save(db, c)

    def test_v10_upgrade_backs_up_once_and_preserves_legacy_receipts(self):
        existing = self.f.start(key="preserve-key")
        home = self.ws.path.parent
        with self.ws.transaction(write=True) as db:
            db.executescript("DROP TABLE cycle_batches; DROP INDEX batch_cycles; PRAGMA user_version=10;")
        for _ in range(2):
            with Workspace(home).transaction() as db:
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 11)
                self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
        backup, = home.glob("before-v11-*.sqlite3")
        with closing(sqlite3.connect(backup)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 10)
        self.assertEqual(self.f.start(key="preserve-key"), existing)
        self.assertTrue(self.service.run_next())
