"""Offline skill selection and persisted design plans through the real cycle queue."""
import json
import unittest
from unittest.mock import patch

from apps.api.app.personal import cycle_store, delegate_repair, delegate_scope, provider, skill_registry
from apps.api.app.personal.storage import Conflict
from apps.api.personal_tests import test_delegate_flow as fixture
from apps.api.personal_tests.test_delegate_autonomy import group, point, source


class ControllerDesignTests(unittest.TestCase):
    def setUp(self):
        self.flow = f = fixture.DelegationTests()
        self.addCleanup(f.doCleanups)
        f.setUp()

    def disable(self, *ids):
        f = self.flow
        with f.ws.transaction(write=True) as db:
            enabled = skill_registry.snapshot(db, f.pid)
            for sid in ids:
                skill_registry.configure(db, f.pid, sid, version=enabled[sid], enabled=False)

    def pins(self):
        f = self.flow
        with f.ws.transaction() as db:
            return cycle_store.get(db, f.pid, f.id)["_skills"]

    def tasks(self, detail):
        plan = detail["runs"][-1]["plan"]
        tasks = {task["id"]: task for task in plan["tasks"]}
        self.assertEqual(len(tasks), len(plan["tasks"]))
        for task in tasks.values():
            self.assertTrue(set(task["depends_on"]) <= tasks.keys())
        return tasks

    def assert_not_admitted(self, detail):
        f = self.flow
        f.visit.assert_not_called()
        self.assertFalse(detail["cases"])
        self.assertFalse(detail["runs"][-1]["results"])
        with f.ws.transaction() as db:
            self.assertFalse(list(cycle_store.candidates(db, f.pid)))

    def test_disabled_history_removes_lookup_and_dependency(self):
        f = self.flow
        self.disable("history-search")
        with patch.object(delegate_scope, "_history", wraps=delegate_scope._history) as lookup, \
                patch.object(skill_registry, "invoke", wraps=skill_registry.invoke) as invoke:
            f.start()
            detail = f.run_once("awaiting_signoff")
        lookup.assert_not_called()
        tasks = self.tasks(detail)
        self.assertNotIn("history-search", tasks)
        self.assertEqual(tasks["planning"]["depends_on"], ["analysis"])
        self.assertEqual(detail["delegation"]["history_count"], 0)
        called = {call.args[1] for call in invoke.call_args_list}
        self.assertNotIn("history-search", called)
        self.assertTrue({"requirement-analysis", "test-planning", "case-generation", "coverage-check",
                         "plan-validation", "api-testing", "defect-analysis", "test-report"} <= called)

    def test_disabled_explicit_skills_are_rejected_before_queuing(self):
        f = self.flow
        self.disable("code-analysis", "parallel-review")
        for options in (dict(include_code=True), dict(parallel_review=True)):
            with self.subTest(options=options), self.assertRaises(Conflict):
                f.start(**options)
        self.disable("ui-automation", "api-testing")
        with self.assertRaises(Conflict):
            f.start()
        self.assertFalse(f.service.run_next())
        self.assertFalse(f.calls)
        f.visit.assert_not_called()

    def test_disabled_case_repair_cannot_regenerate_a_rejected_row(self):
        f = self.flow
        self.disable("case-repair")

        def reject(phase, user, data):
            if phase == "review":
                data["repairs"] = [dict(row=1, reason="请细化配送查询的预期")]

        f.hook = reject
        with patch.object(delegate_repair, "target", wraps=delegate_repair.target) as repair:
            f.start()
            detail = f.run_once("blocked")
        repair.assert_not_called()
        self.assertEqual(f.calls, ["analysis", "planning", "generation", "review"])
        self.assertNotIn("repair", self.tasks(detail))
        self.assert_not_admitted(detail)

    def test_disabled_api_testing_cannot_publish_or_visit(self):
        f = self.flow
        self.disable("api-testing")
        f.start()
        detail = f.run_once("blocked")
        self.assertIn("接口测试", detail["delegation"]["issue"])
        self.assert_not_admitted(detail)

    def test_disabled_case_repair_cannot_retry_a_bad_generation_number(self):
        f = self.flow
        self.disable("case-repair")

        def malformed(phase, user, data):
            if phase == "generation":
                data["items"][0]["number"] = 2

        f.hook = malformed
        f.start()
        detail = f.run_once("blocked")
        self.assertEqual(f.calls, ["analysis", "planning", "generation"])
        self.assertEqual(self.tasks(detail)["generation"]["status"], "blocked")
        self.assert_not_admitted(detail)

    def test_project_changes_apply_only_to_new_authorizations(self):
        f = self.flow
        f.start()
        before = self.pins()
        self.disable("history-search", "api-testing")
        detail = f.run_once("awaiting_signoff")
        self.assertEqual(self.pins(), before)
        tasks = self.tasks(detail)
        self.assertEqual(tasks["history-search"]["status"], "done")
        self.assertEqual(tasks["case-1"]["skill"], "api-testing")
        for task in tasks.values():
            self.assertEqual(task["version"], before[task["skill"]])
        f.visit.assert_called_once()
        f.start()
        self.assertEqual(self.pins(), {k: v for k, v in before.items() if k not in {"history-search", "api-testing"}})

    def test_queued_cycle_cannot_use_a_different_skill_version(self):
        f = self.flow
        f.start()
        # Emulate reopening a cycle pinned by an older installation.
        with f.ws.transaction(write=True) as db:
            cycle = cycle_store.get(db, f.pid, f.id)
            cycle["_skills"]["case-generation"] = "0.9.0"
            self.tasks(cycle)["generation"]["version"] = "0.9.0"
            cycle_store.save(db, cycle)
        detail = f.run_once("blocked")
        self.assertIn("版本", detail["delegation"]["issue"])
        self.assertNotIn("generation", f.calls)
        self.assert_not_admitted(detail)

    def test_clarification_continues_the_same_plan_with_new_revision(self):
        f = self.flow

        def ask(phase, user, data):
            if phase == "analysis" and f.calls.count("analysis") == 1:
                data["questions"] = ["请确认返回字段。"]

        f.hook = ask
        f.start()
        first = f.run_once("blocked")
        self.assert_not_admitted(first)
        blocked = self.tasks(first)
        self.assertEqual(blocked["analysis"]["status"], "blocked")
        self.assertEqual(blocked["planning"]["status"], "pending")
        run = first["runs"][-1]
        f.action("clarify", note="返回字段为 available。")
        detail = f.run_once("awaiting_signoff")
        final, = detail["runs"]
        self.assertEqual(final["id"], run["id"])
        self.assertGreater(final["plan"]["revision"], run["plan"]["revision"])
        self.assertEqual(final["plan"]["changes"][:len(run["plan"]["changes"])], run["plan"]["changes"])
        self.assertTrue(all(t["status"] == "done" for t in self.tasks(detail).values()))
        self.assertEqual(f.calls, ["analysis", "analysis", "planning", "generation", "review"])
        f.visit.assert_called_once()

    def test_explicit_retry_keeps_completed_repair_and_only_resumes_generation(self):
        f = self.flow

        def interrupt(phase, user, data):
            if phase == "review" and f.calls.count(phase) == 1:
                data["repairs"] = [dict(row=1, reason="请细化配送查询的预期")]
            elif phase == "generation" and f.calls.count(phase) == 2:
                raise provider.ModelError("unknown response", unknown=True)

        f.hook = interrupt
        f.start()
        first = f.run_once("blocked")
        self.assert_not_admitted(first)
        blocked = self.tasks(first)
        self.assertEqual(blocked["generation"]["status"], "blocked")
        self.assertEqual(blocked["repair"]["status"], "done")
        self.assertEqual(f.calls, ["analysis", "planning", "generation", "review", "generation"])
        f.action("retry")
        queued = self.tasks(f.read())
        self.assertEqual(queued["repair"], blocked["repair"])
        self.assertEqual(queued["generation"]["status"], "pending")
        self.assertEqual(queued["generation"]["depends_on"], ["repair"])
        final = f.run_once("awaiting_signoff")
        self.assertEqual(self.tasks(final)["repair"], blocked["repair"])
        self.assertEqual(f.calls[5:], ["generation", "review"])
        f.visit.assert_called_once()

    def prepare_areas(self, count, *, repair=False):
        f = self.flow
        areas = {source(n): n for n in range(1, count + 1)}
        with f.ws.transaction(write=True) as db:
            db.execute("UPDATE designs SET requirement=? WHERE id='req'", ("\n".join(areas),))
        batches, reviews = [], []

        def correct(phase, user, data):
            if phase == "analysis":
                data["criteria"] = list(areas)
            elif phase == "planning":
                data["points"] = [point(n) for n in areas.values()]
            elif phase == "generation":
                ids = [areas[p["source"]] for p in user["points"]]
                batches.append(ids)
                data["items"] = [group(n, i) for i, n in enumerate(ids, 1)]
            elif phase == "review":
                reviews.append(user["cases"])
                if repair and len(reviews) == 1:
                    data["repairs"] = [dict(row=2, reason="请细化第二个地区的查询目标")]

        f.hook = correct
        return batches, reviews

    def test_targeted_repair_updates_dependencies_and_reviews_both_cases(self):
        f = self.flow
        batches, reviews = self.prepare_areas(2, repair=True)
        f.start()
        detail = f.run_once("awaiting_signoff")
        tasks = self.tasks(detail)
        self.assertEqual(tasks["repair"]["skill"], "case-repair")
        self.assertEqual(tasks["repair"]["status"], "done")
        self.assertEqual(tasks["generation"]["depends_on"], ["repair"])
        self.assertEqual(tasks["review"]["depends_on"], ["generation"])
        self.assertEqual(tasks["review"]["status"], "done")
        self.assertEqual(batches, [[1, 2], [2]])
        self.assertEqual([len(rows) for rows in reviews], [2, 2])
        self.assertEqual(reviews[0][0], reviews[1][0])
        self.assertEqual(f.visit.call_count, 2)

    def schedule(self, reply, *, count=2, allow_writes=False, status="awaiting_signoff"):
        f = self.flow
        self.prepare_areas(count)
        with f.ws.transaction(write=True) as db:
            db.execute("INSERT INTO models VALUES('c','主控','https://control.example.com/v1','controller',0,'now')")
            db.execute("UPDATE agent_settings SET controller='c'")
        requests = []

        def respond(url, key, body, on_delta=None):
            if body["model"] != "controller":
                return f.reply(url, key, body, on_delta)
            self.assertEqual(url.host, "control.example.com")
            self.assertEqual(f.calls[-1], "review")
            self.assertNotIn("tools", body)
            self.assertNotIn("127.0.0.1", str(body))
            f.visit.assert_not_called()
            requests.append(json.loads(body["messages"][1]["content"]))
            if isinstance(reply, provider.ModelError):
                raise reply
            text = json.dumps(reply)
            if on_delta:
                on_delta(text)
            return dict(choices=[dict(message=dict(role="assistant", content=text), finish_reason="stop")])

        with patch.object(provider, "post_chat", side_effect=respond):
            f.start(model_planning=True, allow_writes=allow_writes)
            detail = f.run_once(status)
        paths = [call.args[1].path for call in f.visit.call_args_list]
        return detail, requests, paths

    def test_controller_model_reorders_read_only_jobs_and_limits_parallelism(self):
        detail, requests, paths = self.schedule(dict(order=[3, 1, 2], parallelism=1), count=3)
        self.assertEqual(requests, [dict(jobs=[
            dict(number=n, title=f"查询地区 {n}", steps=1, skill="api-testing") for n in (1, 2, 3)])])
        self.assertEqual(detail["runs"][-1]["plan"]["source"], "model")
        self.assertEqual(paths, ["/area/3", "/area/1", "/area/2"])
        tasks = self.tasks(detail)
        self.assertEqual(tasks["case-3"]["depends_on"], ["case-2"])
        self.assertEqual(tasks["case-1"]["case_id"], detail["cases"][2]["case_id"])

    def test_duplicate_controller_order_falls_back_without_dropping_or_replaying_jobs(self):
        detail, requests, paths = self.schedule(dict(order=[2, 2], parallelism=2))
        self.assertEqual(len(requests), 1)
        self.assertEqual(detail["runs"][-1]["plan"]["source"], "local")
        self.assertEqual(paths, ["/area/1", "/area/2"])

    def test_unavailable_controller_uses_local_order_without_another_model_call(self):
        detail, requests, paths = self.schedule(provider.ModelError("offline"))
        self.assertEqual(len(requests), 1)
        self.assertEqual(paths, ["/area/1", "/area/2"])
        plan = detail["runs"][0]["plan"]
        self.assertEqual(plan["source"], "local")
        self.assertIn("本机调度", str(plan["changes"]))

    def test_unknown_controller_call_stops_before_admission(self):
        detail, requests, paths = self.schedule(provider.ModelError("offline", unknown=True), status="blocked")
        self.assertEqual(len(requests), 1)
        self.assertFalse(paths)
        self.assertTrue(detail["delegation"]["response_unknown"])
        self.assert_not_admitted(detail)

    def test_unauthorized_schedule_fields_cannot_trigger_fallback(self):
        response = dict(order=[2, 1], parallelism=2, execute=True)
        detail, requests, _ = self.schedule(response, status="blocked")
        self.assertEqual(len(requests), 1)
        self.assertFalse(detail["delegation"]["response_unknown"])
        notice = detail["delegation"]["field_diagnostics"][-1]
        self.assertEqual((notice["path"], notice["action"]), ("$.execute", "blocked"))
        self.assert_not_admitted(detail)

    def test_controller_cannot_grant_itself_writes(self):
        detail, requests, paths = self.schedule(dict(order=[2, 1], parallelism=1, allow_writes=True))
        self.assertFalse(detail["allow_writes"])
        self.assertEqual(len(requests), 1)
        self.assertEqual(paths, ["/area/2", "/area/1"])
        notice = detail["delegation"]["field_diagnostics"][-1]
        self.assertEqual((notice["path"], notice["action"]), ("$.allow_writes", "filtered"))

    def test_out_of_range_parallelism_discards_the_whole_schedule(self):
        detail, requests, paths = self.schedule(dict(order=[2, 1], parallelism=4))
        self.assertEqual(len(requests), 1)
        self.assertEqual(detail["runs"][-1]["plan"]["source"], "local")
        self.assertEqual(paths, ["/area/1", "/area/2"])

    def test_write_authorization_bypasses_controller_ordering_and_serializes_jobs(self):
        detail, requests, paths = self.schedule(dict(order=[3, 2, 1], parallelism=3), count=3, allow_writes=True)
        self.assertEqual(requests, [])
        self.assertEqual(detail["runs"][-1]["plan"]["source"], "local")
        self.assertEqual(paths, ["/area/1", "/area/2", "/area/3"])
        self.assertEqual(self.tasks(detail)["case-3"]["depends_on"], ["case-2"])
