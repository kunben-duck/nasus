"""Verified browser hints are local, revocable preferences, not executable plans."""
from copy import deepcopy
from pathlib import Path
import tempfile
from time import monotonic
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from apps.api.app.personal import cycle_api, cycle_events, cycle_memory as memory, cycle_navigation
from apps.api.app.personal import cycle_store, cycle_ui_runner, storage
from apps.api.app.personal.cycle_service import CycleService
from apps.api.app.personal.cycle_journey import Journey
from apps.api.app.personal.cycle_perception import Control, Scene
from apps.api.app.personal.storage import Workspace, new_id, project_id
from apps.api.personal_tests.test_cycle_auto import delivery_case
from apps.api.personal_tests.test_cycle_navigation import CITY, DELIVERY, menu


class ApplicationMemory(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ws = Workspace(self.home)
        with self.ws.transaction(write=True) as db:
            self.project = project_id(db, "配送")
            self.other = project_id(db, "采购")
            db.execute("""INSERT INTO test_cycles(id,project_id,revision,status,data,created_at,updated_at)
                       VALUES('source',?,1,'running','{}','','')""", (self.project,))
        self.case = dict(case_id="c", number="TC1", auto_ui=True, point="按城市配送",
                         steps=[dict(action="open", path="/dashboard"), CITY,
                                dict(action="click", selector="查询"), dict(action="expect_text", value="可配送")])
        self.run = dict(id="r1", results=[], report=dict(eligible=True), finished_at="now")
        self.cycle = dict(id="source", project_id=self.project, cases=[self.case], runs=[self.run],
                          origin="https://qa.example.org", entry_path="/dashboard",
                          explore=True, browser_authorized=True)

    def publish(self, status="passed", **run):
        journey = Journey(self.ws, self.cycle, self.case, "parent")
        journey.remember(2, ["配送管理", "商品配送"], "textbox")
        journey.remember(3, ["配送记录"], "button")
        result = dict(case_id="c", status=status)
        with self.ws.transaction(write=True) as db:
            journey.finish(db, result, ["配送管理", "商品配送"])
            memory.publish(db, self.cycle, {**self.run, "results": [result], **run})
        self.assertNotIn("_observations", result)

    def read(self, case=None, **changes):
        with self.ws.transaction() as db:
            return memory.recall(db, {**self.cycle, **changes}, case or self.case)

    def test_cross_cycle_preferences_survive_restart_without_executable_content(self):
        self.publish()
        self.ws = Workspace(self.home)
        with self.ws.transaction() as db:
            self.assertEqual(memory.stats(db, self.project), {"count": 1})
            stored = str(tuple(db.execute("SELECT * FROM browser_memory").fetchone()))
            for private in ("上海", "可配送", "城市", "配送", "查询", "qa.example.org", "dashboard", "click"):
                self.assertNotIn(private, stored)
        next_case = deepcopy(self.case)
        next_case.update(case_id="new-case", number="TC2")
        next_case["steps"][1]["value"] = "南京"
        next_cycle = {**self.cycle, "id": "new-cycle", "cases": [next_case], "runs": [{"id": "r2"}]}
        journey = Journey(self.ws, next_cycle, next_case, "next")
        self.assertEqual(journey.previous_role(2), "textbox")
        self.assertEqual(journey.previous_role(4), "")
        self.assertTrue(memory.matches(journey.hints(3), ["配送记录"]))
        self.assertFalse(memory.matches(journey.memory, ["配送管理", "别的入口"]))
        self.assertFalse(memory.matches(journey.memory, ["配送管理", "商品配送", "更多"]))
        planner = cycle_navigation.Navigator(DELIVERY, memory=journey.memory)
        first = menu("root", "配送查询", "配送管理")
        decision = planner.plan(first, CITY)
        self.assertEqual(decision.control.name, "配送管理")
        planner.taken(first, decision.control)
        self.assertEqual(planner.plan(menu("changed", "物流中心"), CITY).control.name, "物流中心")
        self.assertEqual(planner.plan(menu("gone", "删除配送", "支付"), CITY).control, None)

    def test_page_relationships_ignore_text_but_detect_a_new_dialog(self):
        button = Control("1", "button", "提交")
        field = Control("2", "textbox", "标题")
        initial = Scene((button, field), ("工单详情",), "arbitrary")
        renamed = Scene((Control("x", "textbox", "新标题"), button), ("其他部门",), "different")
        popup = Control("x", "textbox", "新标题", region="dialog")
        self.assertEqual(memory.structure(initial, field), memory.structure(renamed, button))
        journey = Journey(self.ws, self.cycle, self.case, "initial")
        journey.remember(2, [], field.role, scene=initial, control=field)
        with self.ws.transaction(write=True) as db:
            result = dict(case_id="c", status="passed")
            journey.finish(db, result, [])
            memory.publish(db, self.cycle, {**self.run, "results": [result]})
        saved = self.read()
        self.assertEqual(saved[2][2], memory.structure(initial, field))
        self.assertNotIn("标题", str(saved))
        next_run = Journey(self.ws, self.cycle, self.case, "next")
        with patch.object(next_run, "send") as event:
            next_run.remember(2, [], field.role, scene=renamed, control=field)
            event.assert_not_called()
            next_run.remember(2, [], popup.role, scene=Scene((popup,), (), "new"), control=popup)
            self.assertEqual(event.call_args.args[0], "memory")

    def test_scope_and_current_authorization_are_mandatory(self):
        self.publish()
        for change in (dict(project_id=self.other), dict(origin="http://qa.example.org"),
                       dict(entry_path="/dashboard#/billing"), dict(allow_writes=True),
                       dict(browser_authorized=False), dict(login_required=True), dict(explore=False)):
            self.assertFalse(self.read(**change))
        self.assertFalse(self.read({**self.case, "point": "另一业务"}))
        self.assertFalse(self.read({**self.case, "steps": [dict(action="click", selector="提交")]}))

    def test_requires_verified_report_and_invalidates_stale_route(self):
        for discarded in (dict(report=None), dict(report=dict(eligible=False)), dict(error="interrupted"),
                          dict(finished_at=""), dict(status="failed"), dict(status="unverified")):
            self.publish(**discarded)
            self.assertFalse(self.read())
        for status in ("unverified", "failed"):
            self.publish()
            self.assertTrue(self.read())
            self.publish(status, report=dict(eligible=False))
            self.assertFalse(self.read())

    def test_invalid_hint_expiry_and_corruption_fall_back_to_fresh_exploration(self):
        self.assertIsNone(memory.observation(["配送管理"], "script"))
        self.assertIsNone(memory.observation(["超长入口"] * 6, "button"))
        self.publish()
        with self.ws.transaction(write=True) as db:
            db.execute("UPDATE browser_memory SET controls=?", ('{"2":["textbox",["跳转"]]}',))
        self.assertFalse(self.read())
        self.publish()
        with self.ws.transaction(write=True) as db:
            db.execute("UPDATE browser_memory SET recorded=0")
        self.assertFalse(self.read())
        with self.ws.transaction(write=True) as db:
            db.execute("DROP TABLE browser_memory")
        self.publish()
        self.assertFalse(self.read())
        self.ws = Workspace(self.home)
        with self.ws.transaction() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 10)
            self.assertEqual(memory.stats(db, self.project), {"count": 0})

    def test_bounded_and_project_scoped_clear_cannot_resurrect_inflight_hints(self):
        with patch.object(memory, "MAX_TARGETS", 2):
            for title in ("第一", "第二", "第三"):
                self.case["point"] = title
                self.publish()
        self.assertFalse(self.read({**self.case, "point": "第一"}))
        with self.ws.transaction(write=True) as db:
            cycle_events.append(db, "source", "r1", activity_id="node", parent_activity_id=None,
                                role="browser", label="浏览器", kind="activity.started")
        app = FastAPI()
        app.include_router(cycle_api.router(SimpleNamespace(ws=self.ws)))
        client = self.enterContext(TestClient(app))
        path = f"/local/v1/projects/{self.project}/cycles/memory"
        self.assertEqual(client.get(path).json(), {"count": 2})
        headers = {"Idempotency-Key": new_id()}
        self.assertEqual(client.post(path + "/clear", json={}).status_code, 422)
        self.assertEqual(client.post(path + "/clear", headers=headers, json={}).json(), {"count": 0})
        self.publish()
        self.assertFalse(self.read())
        self.run["id"] = "r2"
        self.publish()
        self.assertTrue(self.read())
        # Replaying an earlier clear command must not erase new observations.
        self.assertEqual(client.post(path + "/clear", headers=headers).json(), {"count": 1})
        self.assertEqual(client.get(path.replace(self.project, self.other)).json(), {"count": 0})
        self.assertTrue(self.read())


    def test_report_publication_and_live_memory_events_across_independent_cycles(self):
        # The service, planner, gate and event history are real. Replace just the
        # browser transport so this path also runs on hosts without Chromium.
        with self.ws.transaction(write=True) as db:
            db.execute("INSERT INTO designs(id,project_id,requirement,status) VALUES('r',?,'配送','ready')",
                       (self.project,))
            db.execute("INSERT INTO points(id,design_id,title,criteria) VALUES('p','r','配送查询','[]')")
            cid = storage.insert_case(db, "p", delivery_case())
            db.execute("UPDATE revisions SET confirmed=1 WHERE case_id=?", (cid,))
        command = cycle_store.AutoStart(url="http://127.0.0.1:8181/", authorized=True, browser_authorized=True,
                                        explore=True, cases=[dict(case_id=cid, revision=1, design_revision=1)])

        async def transport(origin, steps, writes, progress, frame, stopping, explorer):
            evidence = []
            for i, step in enumerate(steps, 1):
                explorer.log.focus(step, i)
                if step.action in {"fill", "click"}:
                    role = "textbox" if step.action == "fill" else "button"
                    explorer.log.remember(i, ["配送管理"] if i == 2 else [], role)
                    explorer.log.send("match", "核对控件", label=step.selector)
                explorer.outcome(step, "passed", "通过")
                evidence.append(cycle_ui_runner._evidence(step, i, "passed", "通过", monotonic()))
                progress(evidence[-1])
            return evidence

        worker = CycleService(self.ws)
        for expected in (False, True):
            identifier = worker.dispatch(self.project, command, new_id())["id"]
            with patch.object(cycle_ui_runner, "_run", side_effect=transport):
                self.assertTrue(worker.run_next())
            with self.ws.transaction() as db:
                cycle = cycle_store.detail(db, self.project, identifier)
                events = cycle_events.events(db, identifier)
            run = cycle["runs"][0]
            self.assertTrue(run["report"]["eligible"], run["report"]["blockers"])
            self.assertNotIn("_observations", run["results"][0])
            self.assertEqual(any(item["phase"] == "memory" for item in run["results"][0]["exploration"]), expected)
            nodes = [item for item in events if item["label"].startswith("应用记忆")]
            self.assertEqual([item["kind"] for item in nodes],
                             ["activity.started", "browser.explore", "activity.completed"] if expected else [])
            self.assertTrue(all(item["role"] == "analyst" and item["parent_activity_id"] == run["activities"][cid]
                                for item in nodes))
