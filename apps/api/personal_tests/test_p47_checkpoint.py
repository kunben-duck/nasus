"""P47. Login interruptions preserve the run, completed evidence and paid model boundaries."""
import asyncio
from contextlib import asynccontextmanager
import json
import unittest
from unittest.mock import AsyncMock, Mock, patch

from apps.api.app.personal import (cycle_events, cycle_login, cycle_runner, cycle_service,
                                   cycle_store, delegate_preflight)
from apps.api.app.personal.storage import Conflict, new_id
from apps.api.personal_tests import test_cycle_login_flow as base, test_delegate_p14 as strategy


class LoginCheckpoints(unittest.TestCase):
    setUp = base.LoginCycles.setUp
    require = base.LoginCycles.require
    probe = base.LoginCycles.probe
    execute = base.LoginCycles.execute
    plan = base.LoginCycles.plan

    def test_initial_check_on_restart_precedes_model_calls_and_preserves_run(self):
        f = self.flow
        f.start(login_id=self.window, allow_writes=True)
        first = f.read()["runs"][0]["id"]
        replacement = cycle_service.CycleService(f.ws)
        self.addCleanup(replacement.logins.close)
        with f.ws.transaction(write=True) as db:
            cycle_service.recover(db)
        self.assertTrue(replacement.run_next())
        self.assertFalse(replacement.run_next())
        d = f.read()
        self.assertEqual(d["status"], "waiting_login")
        self.assertEqual(d["login_diagnostic"]["code"], "window_closed")
        self.assertIs(d["login_diagnostic"]["write_uncertain"], False)
        self.assertFalse(f.calls or self.sent)
        self.window = new_id()
        f.action("reauth", login_id=self.window)
        final = f.run_once("awaiting_signoff")
        self.assertEqual([run["id"] for run in final["runs"]], [first])
        self.assertNotIn("login_diagnostic", final)
        self.assertEqual(len(self.sent), 1)

    def test_shared_window_replacement_never_rebinds_another_queued_cycle(self):
        f = self.flow
        first = f.start(login_id=self.window)
        second = f.start(login_id=self.window)
        self.window = new_id()
        self.assertTrue(self.worker.run_next())
        self.assertTrue(self.worker.run_next())
        self.assertFalse(f.calls or self.sent)
        for f.id in (first, second):
            self.assertEqual(f.read()["status"], "waiting_login")
        f.action("reauth", login_id=self.window)
        f.run_once("awaiting_signoff")
        f.id = first
        self.assertEqual(f.read()["status"], "waiting_login")
        self.assertEqual(len(self.sent), 1)

    def test_lost_window_between_analysis_and_planning_does_not_rebill_analysis(self):
        f = self.flow

        def close_after_call(phase, user, data):
            if phase == "analysis":
                self.window = None

        f.hook = close_after_call
        f.start(login_id=self.window)
        waiting = f.run_once("waiting_login")
        self.assertEqual(f.calls, ["analysis"])
        self.assertEqual(waiting["delegation"]["stage"], "planning")
        self.assertIs(waiting["login_diagnostic"]["write_uncertain"], False)
        self.window = new_id()
        f.action("reauth", login_id=self.window)
        f.run_once("awaiting_signoff")
        self.assertEqual(f.calls, ["analysis", "planning", "generation", "review"])

    def test_no_replay_of_a_finished_write_after_read_only_interruption(self):
        f = self.flow
        self.plan(base.WRITE, base.READ)
        old = self.window
        error = cycle_login.LoginRequired("http_denied", phase="http", status=401, write_uncertain=False)
        error.diagnostic.update(message="private-message", url="private-url", cookie="private-cookie")

        def expired(cycle, case, progress):
            if self.sent:
                raise error
            return self.execute(cycle, case, progress)

        self.windows.execute_http.side_effect = expired
        f.start(login_id=self.window, allow_writes=True)
        waiting = f.run_once("waiting_login")
        run, = waiting["runs"]
        info = waiting["login_diagnostic"]
        self.assertEqual(info["case_number"], waiting["cases"][1]["number"])
        self.assertEqual((info["code"], info["phase"], info["status"], info["step"]), ("http_denied", "http", 401, 1))
        self.assertIs(info["write_uncertain"], False)
        self.assertEqual(run["login_interruptions"], [info])
        self.assertEqual(len(run["results"]), 1)
        with f.ws.transaction() as db:
            events = cycle_events.events(db, f.id, limit=1000)
            event, = [e for e in events if e["label"] == "统一认证" and e["kind"] == "activity.waiting"]
            self.assertEqual(json.loads(event["detail"])["login_diagnostic"], info)
        self.assertNotIn("private-", str((waiting, events)))
        self.window = new_id()
        self.windows.execute_http.side_effect = self.execute
        f.action("reauth", login_id=self.window)
        final = f.run_once("awaiting_signoff")
        self.assertEqual(final["runs"][0]["id"], run["id"])
        self.assertEqual(final["runs"][0]["login_interruptions"], [info])
        markdown = final["runs"][0]["report"]["markdown"]
        self.assertIn(info["message"], markdown)
        self.assertNotIn("private-", markdown)
        self.assertEqual(final["runs"][0]["results"][0], run["results"][0])
        self.assertEqual(self.sent, [(old, "POST", "/orders"), (self.window, "GET", "/delivery")])
        self.assertEqual(f.calls, ["analysis", "planning", "generation", "review"])

    def test_window_closed_between_cases_writes_only_once_and_unclaims_task(self):
        self.plan(base.WRITE, base.READ)
        f = self.flow
        old = self.window

        def close(cycle, case, progress):
            result = self.execute(cycle, case, progress)
            self.window = None
            return result

        self.windows.execute_http.side_effect = close
        f.start(login_id=old, allow_writes=True)
        waiting = f.run_once("waiting_login")
        info = waiting["login_diagnostic"]
        second = waiting["cases"][1]
        self.assertEqual(info["case_number"], second["number"])
        self.assertIs(info["write_uncertain"], False)
        tasks = waiting["runs"][0]["plan"]["tasks"]
        self.assertEqual(next(t for t in tasks if t.get("case_id") == second["case_id"])["status"], "pending")
        self.assertFalse(any(t["status"] == "running" for t in tasks))
        self.window = new_id()
        self.windows.execute_http.side_effect = self.execute
        f.action("reauth", login_id=self.window)
        f.run_once("awaiting_signoff")
        self.assertEqual(self.sent, [(old, "POST", "/orders"), (self.window, "GET", "/delivery")])

    def test_completed_step_in_interrupted_case_requires_repeat_even_after_read_signal(self):
        self.plan(base.WRITE)
        f = self.flow

        def after_write(cycle, case, progress):
            self.execute(cycle, case, progress)
            raise cycle_login.LoginRequired("park_failed", phase="idle", write_uncertain=False)

        self.windows.execute_http.side_effect = after_write
        f.start(login_id=self.window, allow_writes=True)
        waiting = f.run_once("waiting_login")
        self.assertIs(waiting["login_diagnostic"]["write_uncertain"], True)
        self.assertIn("重复执行", waiting["login_message"])
        self.window = new_id()
        with self.assertRaises(Conflict):
            f.action("reauth", login_id=self.window)
        self.assertFalse(self.worker.run_next())
        self.assertEqual(len(self.sent), 1)

    def test_legacy_waiting_record_without_diagnostic_still_requires_repeat(self):
        self.plan(base.WRITE)
        f = self.flow
        self.windows.execute_http.side_effect = cycle_login.LoginRequired("http_denied", write_uncertain=True)
        f.start(login_id=self.window, allow_writes=True)
        f.run_once("waiting_login")
        with f.ws.transaction(write=True) as db:
            cycle = cycle_store.get(db, f.pid, f.id)
            cycle.pop("login_diagnostic")
            cycle_store.save(db, cycle)
        self.window = new_id()
        with self.assertRaises(Conflict):
            f.action("reauth", login_id=self.window)
        self.windows.execute_http.side_effect = self.execute
        f.action("reauth", login_id=self.window, confirm_repeat=True)
        f.run_once("awaiting_signoff")


class ExplorationCheckpoint(unittest.TestCase):
    def test_scan_verifies_exact_entry_and_stops_reading_when_login_appears(self):
        cycle = dict(origin=base.ORIGIN, entry_path="/qa/#/home")
        page = Mock(url=base.ORIGIN + "/qa/#/home", goto=AsyncMock())
        scope = Mock(check_page=AsyncMock(side_effect=[None, cycle_login.LoginRequired("login_form")]))
        labels = AsyncMock(return_value=[])
        page.locator.return_value.filter.return_value.evaluate_all = labels
        notify = Mock()

        @asynccontextmanager
        async def active_tab(*args, **kwargs):
            self.assertEqual(kwargs, dict(entry=page.url, notify=notify))
            yield scope

        with patch.object(delegate_preflight.cycle_login_ui, "active_tab", active_tab):
            with self.assertRaises(cycle_login.LoginRequired):
                asyncio.run(delegate_preflight._confirmed(page, cycle, lambda: False, ["查询"], notify))
        labels.assert_awaited_once()

    def test_interrupted_read_only_preflight_resumes_only_that_observation(self):
        inspect = delegate_preflight.inspect
        fixture = strategy.StrategyFlow()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        fixture.rules[1] = strategy.UPLOAD.replace(".xlsx", ".unsupported")
        fixture.scan.side_effect = inspect
        f = fixture.f
        self.addCleanup(f.service.logins.close)
        logins = f.service.logins
        self.enterContext(patch.object(logins, "require"))
        failure = cycle_login.LoginRequired("login_form", phase="prepare", write_uncertain=False)
        probe = self.enterContext(patch.object(logins, "_submit", side_effect=[failure, []]))
        self.enterContext(patch.object(logins, "execute_http", side_effect=lambda cycle, case, progress:
                                       cycle_runner.execute(cycle["origin"], case, progress)))
        fixture.start(login_id=new_id(), allow_writes=True)
        first = f.run_once("waiting_login")
        self.assertEqual(first["login_diagnostic"]["code"], "login_form")
        self.assertEqual(first["delegation"]["stage"], "planning")
        self.assertNotIn("case_number", first["login_diagnostic"])
        self.assertFalse(fixture.proposals)
        with f.ws.transaction() as db:
            work = cycle_store.get(db, f.pid, f.id)["_work"]
            self.assertFalse(work["in_flight"])
            self.assertNotIn("observations", work["strategy"])
        f.action("reauth", login_id=new_id())
        final = f.run_once("blocked")
        self.assertEqual(first["runs"][0]["id"], final["runs"][0]["id"])
        self.assertEqual(f.calls.count("analysis"), 1)
        self.assertEqual(probe.call_count, 2)
        self.assertEqual(len(fixture.proposals), 1)
