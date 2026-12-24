"""Exercise the public cycle, authenticated dispatch guards and live dependencies."""
from copy import deepcopy
import json
from threading import Barrier, Lock
from time import monotonic
import unittest
from unittest.mock import patch

from apps.api.app.personal import (controller_actions, controller_plan, cycle_events, cycle_execution,
                                   cycle_schedule, cycle_store, cycle_ui_runner, delegate_store)
from apps.api.app.personal.storage import Conflict
from apps.api.personal_tests import test_delegate_p14 as flow
from apps.api.personal_tests.test_p16_isolation import CHAT

OTHER = CHAT.replace("你好", "查询区域")


class InstanceSchedule(unittest.TestCase):
    def setUp(self):
        self.plan = flow.StrategyFlow()
        self.addCleanup(self.plan.doCleanups)
        self.plan.setUp()
        self.f = self.plan.f
        self.plan.rules = [flow.READ, CHAT, flow.UPLOAD, OTHER]
        self.enterContext(patch.object(cycle_ui_runner, "execute", side_effect=self.browser))
        self.lock = Lock()
        self.visits, self.outcomes = [], {}
        self.pause = False

    def start(self, *, linked=False):
        requirement = list(self.plan.rules)
        # Draft the child first. Only its actual parent's evidence can release it.
        if linked:
            requirement.append("AC-002 依赖 AC-004，前置失败时不执行。")
        with self.f.ws.transaction(write=True) as db:
            db.execute("UPDATE designs SET requirement=? WHERE id='req'", ("\n".join(requirement),))
        self.ready = Barrier(2 if linked else 3, timeout=15)
        self.f.start(allow_writes=True, prepare_sessions=True)

    def browser(self, origin, case, progress, *, allow_writes, **options):
        start = monotonic()
        origin, steps = cycle_ui_runner._validate_case(origin, case, allow_writes)
        self.assertTrue(allow_writes)
        instance = case["environment"]["instance"]
        mode = case["environment"]["mode"]
        identities = case["_instances"]
        with self.lock:
            self.visits.append((instance, mode))
        if mode == "continue":
            self.assertEqual(identities.lookup(origin, instance), "ephemeral-" + instance)
        else:
            identities.bind(origin, instance, "ephemeral-" + instance)
            self.ready.wait()  # Would time out if independent writes are still serialized.
        case["_prepare_event"]("已核对业务会话")
        if self.pause and instance == "AC-003":
            self.f.action("pause")
        outcome = self.outcomes.get(instance, "passed")
        evidence = []
        for index, step in enumerate(steps, 1):
            status = outcome if index == len(steps) else "passed"
            evidence.append(cycle_ui_runner._evidence(step, index, status, "验证页面", start))
            progress(evidence[-1])
        return cycle_ui_runner._result(case, evidence, start)

    def events(self):
        with self.f.ws.transaction() as db:
            return cycle_events.events(db, self.f.id, limit=1500)

    def test_three_independent_sessions_overlap_one_run_without_leaking_its_bindings(self):
        self.start()
        detail = self.f.run_once("awaiting_signoff")
        events = self.events()
        self.assertCountEqual(self.visits, [("AC-002", "fresh"), ("AC-003", "existing"), ("AC-004", "fresh")])
        self.assertEqual(detail["runs"][0]["report"]["passed"], 4)
        self.assertEqual(len({e["activity_id"] for e in events if "已核对业务会话" in e["text"]}), 3)
        self.assertTrue(any("并行调度" in e["text"] for e in events))
        self.assertNotIn("ephemeral-", str((detail, events)))
        self.assertNotIn("_instances", str(detail))
        self.assertNotIn("_prepare_event", str(detail))
        self.f.action("return", note="重新核验", report_id=detail["runs"][-1]["report"]["id"])
        self.f.action("supplement", note="同一原文重测", browser_authorized=True)
        renewed = self.f.run_once("awaiting_signoff")
        self.assertEqual(len(self.visits), 6)
        self.assertEqual(renewed["runs"][-1]["report"]["passed"], 4)

    def test_real_parent_evidence_releases_child_and_excludes_unrelated_wave_edges(self):
        self.start(linked=True)
        detail = self.f.run_once("awaiting_signoff")
        self.assertEqual(self.visits[-1], ("AC-004", "continue"))
        self.assertCountEqual(self.visits[:2], [("AC-003", "existing"), ("AC-004", "fresh")])
        scenes = detail["delegation"]["scenarios"]
        child, peer, parent = (s["activity_id"] for s in scenes[1:])
        edges = {e["activity_id"]: json.loads(e["detail"])["requires"] for e in self.events()
                 if e["kind"] == "activity.dependencies"}
        self.assertTrue(any(parent in edges[n] for n in edges[child]))
        self.assertFalse(any(peer in edges[n] for n in edges[child]))

    def test_failed_parent_does_not_execute_child_or_cancel_unrelated_scenarios(self):
        self.start(linked=True)
        self.outcomes["AC-004"] = "failed"
        result = self.f.run_once("blocked")
        scenes = result["delegation"]["scenarios"]
        self.assertEqual([s["execution_status"] for s in scenes], ["passed", "blocked", "passed", "failed"])
        self.assertIn("前置场景 AC-004", scenes[1]["execution_reason"])
        self.assertCountEqual(self.visits, [("AC-003", "existing"), ("AC-004", "fresh")])
        self.assertEqual(len(result["issues"]), 1)
        self.assertFalse(result["runs"][-1]["report"]["eligible"])

    def test_pause_finishes_dispatched_writes_then_resume_uses_new_checkpoint(self):
        self.start()
        self.pause = True
        paused = self.f.run_once("paused")
        self.assertEqual(len(paused["runs"][0]["results"]), 3)
        self.f.visit.assert_not_called()
        self.f.action("resume")
        resumed = self.f.run_once("awaiting_signoff")
        self.assertEqual(len(resumed["runs"]), 1)
        self.assertEqual(len(self.visits), 3)
        self.f.visit.assert_called_once()

    def test_clean_pause_and_resume_retains_only_the_same_runs_confirmed_marker(self):
        self.start(linked=True)
        self.pause = True
        paused = self.f.run_once("paused")
        self.assertCountEqual(self.visits, [("AC-003", "existing"), ("AC-004", "fresh")])
        self.assertIn(self.f.id, self.f.service._paused_instances)
        self.assertNotIn("ephemeral-", str(paused))
        self.f.action("resume")
        done = self.f.run_once("awaiting_signoff")
        self.assertEqual(self.visits[-1], ("AC-004", "continue"))
        self.assertEqual(len(self.visits), 3)
        self.assertEqual(done["runs"][0]["report"]["passed"], 4)
        self.assertFalse(self.f.service._paused_instances)

    def test_legacy_service_block_can_retry_on_native_network_without_additional_grant(self):
        self.start(linked=True)
        # Persist the old signed scope and a mixed P23 denial. Neither the
        # stored grant nor the ungrantable event can revive interception.
        with self.f.ws.transaction(write=True) as db:
            legacy = cycle_store.get(db, self.f.pid, self.f.id)
            legacy["browser_origins"] = ["https://old.example"]
            legacy["_authorization"] = delegate_store.authorization(legacy)
            run = legacy["runs"][-1]
            run.pop("native_page_network", None)
            run["browser_origins"] = list(legacy["browser_origins"])
            cycle_store.save(db, legacy)

        def interrupted(*args, **kwargs):
            case = args[1]
            if case["environment"]["mode"] != "continue":
                return self.browser(*args, **kwargs)
            result = self.browser(*args, **kwargs)
            result["steps"][-1]["status"] = "unverified"
            return dict(result, status="unverified", summary="接口访问受阻", network_replay_safe=False,
                        network=[dict(severity="blocked", grantable=ok, phase="open", origin=origin,
                                      method="GET", resource_type=kind, step=1) for origin, kind, ok in (
                                          ("https://config.example", "fetch", True),
                                          ("https://assets.example", "other", False))])

        with patch.object(cycle_ui_runner, "execute", side_effect=interrupted):
            blocked = self.f.run_once("blocked")
            self.assertNotIn("pending_origins", blocked)
            self.assertNotIn("ephemeral-", str(blocked))
        self.f.action("retry")
        done = self.f.run_once("awaiting_signoff")
        self.assertTrue(done["runs"][-1]["native_page_network"])
        self.assertNotIn("browser_origins", done["runs"][-1])
        self.assertIn("页面请求由浏览器原生处理", done["runs"][-1]["report"]["markdown"])
        self.assertIn("受阻，不可扩展授权", done["runs"][0]["report"]["markdown"])
        self.assertEqual(done["runs"][-1]["report"]["passed"], 4)
        self.assertEqual(done["runs"][0]["report"], blocked["runs"][0]["report"])
        self.assertEqual(self.visits.count(("AC-004", "fresh")), 2)
        self.assertEqual(self.visits.count(("AC-004", "continue")), 2)
        self.assertNotIn("ephemeral-", str(done))
        self.assertFalse(self.f.service._paused_instances)

    def test_a_changed_login_cannot_recover_a_paused_instance(self):
        self.start(linked=True)
        self.pause = True
        paused = self.f.run_once("paused")
        instances = cycle_schedule.acquire(self.f.service, dict(paused, _login_id="replaced-window"))
        with self.assertRaises(cycle_ui_runner._Unavailable):
            instances.lookup(paused["origin"], "AC-004")
        self.assertFalse(self.f.service._paused_instances)

    def test_only_bound_independent_cases_are_parallel_and_rechecked_on_dispatch(self):
        self.start(linked=True)
        self.f.run_once("awaiting_signoff")
        with self.f.ws.transaction() as db:
            cycle = cycle_store.get(db, self.f.pid, self.f.id)
        child, peer, parent, api = cycle["cases"]
        self.assertEqual(cycle_schedule.batch(cycle, [parent, child, peer]), [parent, peer])
        self.assertEqual(cycle_schedule.batch(cycle, [parent, api]), [parent])
        signed_in = dict(cycle, login_required=True)
        self.assertEqual(cycle_schedule.batch(signed_in, [parent, peer]), [parent])
        cycle["runs"][-1]["results"] = []
        with patch.object(controller_plan, "next_batch", return_value=[parent, child]), self.assertRaises(Conflict):
            cycle_execution._planned_batch(cycle, 3)
        invalid = deepcopy(peer)
        invalid["environment"]["instance"] = "AC-002"
        detached = dict(peer)
        detached.pop("environment")
        for case in (invalid, detached, peer):  # Last case has no live dispatch context.
            with self.subTest(case=case.get("environment")), self.assertRaises(Conflict):
                controller_actions.run_ui(self.f.service, cycle, case, self.fail, self.fail)
        for revoke in ("prepare_sessions", "authorized", "allow_writes", "browser_authorized"):
            with self.subTest(revoke=revoke), self.assertRaises(Conflict):
                cycle_schedule.instance({**cycle, revoke: False}, peer)

    def test_mismatched_instance_does_not_open_window_or_prevent_peer_execution(self):
        self.start()
        self.ready = Barrier(2, timeout=15)
        bind = controller_plan.bind

        def replace_metadata(cycle):
            bind(cycle)
            cycle["cases"][0]["environment"]["instance"] = "AC-003"
        with patch.object(controller_plan, "bind", side_effect=replace_metadata):
            result = self.f.run_once("blocked")
        self.assertCountEqual(self.visits, [("AC-003", "existing"), ("AC-004", "fresh")])
        self.assertEqual(result["runs"][-1]["report"]["passed"], 3)
        self.assertFalse(result["issues"])
