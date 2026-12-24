"""Offline delegation with real persistence, structured model transport and P4 gating."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from apps.api.app.personal import (cycle_events, cycle_runner, cycle_service, cycle_store as store,
                                    delegate_scope, delegate_store, provider)
from apps.api.app.personal.storage import Conflict, Workspace, new_id, project_id

SOURCE = "GET /delivery 返回 HTTP 200，available = true。"


class DelegationTests(unittest.TestCase):
    def setUp(self):
        self.ws = Workspace(Path(self.enterContext(tempfile.TemporaryDirectory())))
        with self.ws.transaction(write=True) as db:
            self.pid = project_id(db, "配送")
            self.other = project_id(db, "订单")
            db.execute("INSERT INTO designs(id,project_id,status,requirement) VALUES('req',?,'draft',?)",
                       (self.pid, SOURCE))
            db.execute("INSERT INTO models VALUES('a','分析','https://example.com/v1','analyst',1,'now')")
            db.execute("INSERT INTO models VALUES('g','生成','https://example.com/v1','generator',0,'now')")
            db.execute("UPDATE agent_settings SET generator='g'")
        self.service = cycle_service.CycleService(self.ws)
        self.calls = []
        self.decision_calls = []
        self.review_decisions = lambda user, data: None
        self.enterContext(patch.object(self.ws.model_keys, "get", return_value="temporary-key"))
        self.enterContext(patch.object(provider, "post_chat", side_effect=self.reply))
        self.visit = self.enterContext(patch.object(cycle_runner, "_evaluate", return_value=("passed", "HTTP 200")))
        self.hook = lambda phase, user, data: None

    def reply(self, url, key, body, on_delta=None):
        self.assertTrue(body["stream"])
        self.assertNotIn("tools", body)
        self.assertNotIn("127.0.0.1", str(body))
        user = json.loads(body["messages"][1]["content"])
        system = body["messages"][0]["content"]
        if "clarification_items" in user:
            self.assertEqual(body["model"], "analyst")
            self.decision_calls.append(user)
            result = dict(reviews=[dict(id=i["id"], verdict=i["kind"], reason=i["reason"] or "需明确业务规则。")
                                   for i in user["clarification_items"]])
            self.review_decisions(user, result)
            text = json.dumps(result, ensure_ascii=False)
            on_delta(text)
            return dict(choices=[dict(message=dict(role="assistant", content=text), finish_reason="stop")])
        if "strategy_items" in user:
            # This fixture's rejection clause lacks the operation and rejection rule.
            self.assertEqual([i["rule"] for i in user["strategy_items"]], ["必须显示拒绝原因"])
            self.assertEqual(body["model"], "generator")
            text = json.dumps(dict(strategies=[dict(id=user["strategy_items"][0]["id"],
                                                  verdict="missing", reason="哪种业务状态会触发拒绝？")]))
            on_delta(text)
            return dict(choices=[dict(message=dict(role="assistant", content=text), finish_reason="stop")])
        if "需求质量评估" in system:
            phase = "analysis"
            result = dict(summary="有明确预期", criteria=[SOURCE], questions=[], risks=["结果必须为布尔值"])
        elif "revisable_ids" in user:
            phase = "planning"
            result = dict(points=[dict(title="配送状态", source=SOURCE)], reuse=[], revisions=[], questions=[])
        elif "points" in user:
            phase = "generation"
            result = dict(items=[dict(number=1, cases=[dict(title="配送查询", precondition="", steps=[
                dict(action="GET /delivery", expected="HTTP 200，available = true")])])])
        elif "用例质量复核" in system:
            phase = "review"
            result = dict(summary="通过独立复核", issues=[])
        else:
            raise AssertionError("Unexpected model call")
        self.assertEqual(body["model"], "analyst" if phase in ("analysis", "review") else "generator")
        self.calls.append(phase)
        self.hook(phase, user, result)
        text = json.dumps(result, ensure_ascii=False)
        on_delta(text)
        return dict(choices=[dict(message=dict(role="assistant", content=text), finish_reason="stop")])

    def start(self, key=None, **extra):
        options = dict(url="http://127.0.0.1:8181/qa", authorized=True, browser_authorized=True,
                       design_id="req", design_revision=1)
        self.id = self.service.dispatch(self.pid, store.Delegate(**(options | extra)), key or new_id())["id"]
        return self.id

    def read(self):
        with self.ws.transaction() as db:
            return store.detail(db, self.pid, self.id)

    def action(self, action, **extra):
        command = store.Action(revision=self.read()["revision"], action=action, **extra)
        self.service.dispatch(self.pid, command, new_id(), self.id)

    def run_once(self, expected):
        self.assertTrue(self.service.run_next())
        detail = self.read()
        self.assertEqual(detail["status"], expected, detail["delegation"])
        self.assertFalse(self.service.run_next())
        return detail

    def test_single_receipt_to_human_gate_and_frozen_retest(self):
        key = new_id()
        self.assertEqual(self.start(key), self.start(key))
        with self.assertRaises(Conflict):
            self.start(key, allow_writes=True)
        d = self.run_once("awaiting_signoff")
        self.assertFalse(d["signature"])
        self.assertEqual(d["delegation"]["generated"], 1)
        self.assertEqual(d["cases"][0]["steps"][0]["method"], "GET")
        report = d["runs"][0]["report"]
        self.assertIn("通过独立复核", report["markdown"])
        self.assertIn("布尔值", report["markdown"])
        with self.ws.transaction() as db:
            log = cycle_events.events(db, self.id)
            self.assertEqual(len(list(store.candidates(db, self.pid))), 1)
        self.assertEqual({e["run_id"] for e in log}, {d["runs"][0]["id"]})
        self.assertNotIn("temporary-key", str(log))
        self.assertTrue(any(e["kind"] == "progress" and "字符" in e["text"] for e in log))
        self.assertTrue(any(e["kind"] == "activity.dependencies" and
                            d["runs"][0]["admission"] in e["detail"] for e in log))
        self.action("return", note="再次验证", report_id=report["id"])
        with self.assertRaises(Conflict):
            self.action("supplement", note="扩大范围", browser_authorized=True, auto_cases=[
                dict(case_id="other", revision=1, design_revision=1)])
        self.action("supplement", note="复测", browser_authorized=True)
        fresh = self.run_once("awaiting_signoff")
        self.assertEqual(self.calls, ["analysis", "planning", "generation", "review"])
        self.assertEqual(self.visit.call_count, 2)
        with self.assertRaises(Conflict):
            self.action("sign", name="用户", note="已核对", report_id=report["id"])
        self.action("sign", name="用户", note="已核对", report_id=fresh["runs"][-1]["report"]["id"])
        self.assertEqual(self.read()["status"], "released")

    def test_template_never_reuses_write_permission_or_other_project_settings(self):
        self.start(allow_writes=True, include_code=True, build="old")
        with self.ws.transaction() as db:
            saved = delegate_store.defaults(db, self.pid)
            self.assertTrue(saved["include_code"])
            self.assertFalse({"build", "authorized", "allow_writes", "browser_authorized", "design_id"} & saved.keys())
            self.assertEqual(delegate_store.defaults(db, self.other), {})
        self.start(remember=False)
        with self.ws.transaction() as db:
            self.assertEqual(delegate_store.defaults(db, self.pid), {})

    def test_clarification_restarts_analysis_on_original_task_without_executing_partial_scope(self):
        def question(phase, user, data):
            if phase == "analysis" and "\n" not in user["requirement"]:
                data.update(questions=["请确认返回字段。"])
        self.hook = question
        self.start()
        first = self.run_once("blocked")
        self.assertEqual(first["delegation"]["questions"], ["请确认返回字段。"])
        for action in ("retry", "regress", "sign"):
            with self.subTest(action=action), self.assertRaises(Conflict):
                self.action(action, build="v2")
        self.visit.assert_not_called()
        self.action("clarify", note="返回字段为 available。")
        d = self.run_once("awaiting_signoff")
        self.assertEqual(d["runs"][0]["id"], first["runs"][0]["id"])
        self.assertEqual(d["delegation"]["answers"], ["返回字段为 available。"])
        self.assertEqual(self.calls.count("analysis"), 2)

    def test_review_objection_or_missing_criterion_never_publishes_cases(self):
        for phase_to_fail in ("review", "analysis"):
            def reject(phase, user, data):
                if phase == phase_to_fail:
                    if phase == "review":
                        data["issues"] = ["缺少拒绝场景"]
                    else:
                        data["criteria"] = [SOURCE, "必须显示拒绝原因"]
            if phase_to_fail == "analysis":
                with self.ws.transaction(write=True) as db:
                    db.execute("UPDATE designs SET requirement=? WHERE id='req'", (SOURCE + "\n必须显示拒绝原因",))
            self.hook = reject
            self.start()
            d = self.run_once("blocked")
            self.assertTrue(d["delegation"]["questions"])
            self.assertFalse(d["cases"])
        self.visit.assert_not_called()
        with self.ws.transaction() as db:
            self.assertFalse(list(store.candidates(db, self.pid)))

    def test_pause_during_model_io_keeps_completed_stage(self):
        def pause(phase, user, data):
            if phase == "analysis":
                self.action("pause")
        self.hook = pause
        self.start()
        self.run_once("paused")
        self.assertEqual(self.calls, ["analysis"])
        self.action("resume")
        self.run_once("awaiting_signoff")
        self.assertEqual(self.calls.count("analysis"), 1)

    def test_unknown_call_requires_explicit_retry_from_last_checkpoint(self):
        def interrupt(phase, user, data):
            if phase == "generation" and self.calls.count(phase) == 1:
                raise provider.ModelError("unknown response", unknown=True)
        self.hook = interrupt
        self.start()
        d = self.run_once("blocked")
        self.assertIn("计费", d["delegation"]["issue"])
        self.assertFalse(d["cases"])
        self.action("retry")
        self.run_once("awaiting_signoff")
        self.assertEqual(self.calls, ["analysis", "planning", "generation", "generation", "review"])
        self.visit.assert_called_once()

    def test_recovery_distinguishes_a_safe_checkpoint_from_in_flight_model_io(self):
        self.start()
        for inflight, expected in ((False, "queued"), (True, "blocked")):
            with self.ws.transaction(write=True) as db:
                c = store.get(db, self.pid, self.id)
                c.update(status="running", _active=True)
                c["_work"]["in_flight"] = inflight
                store.save(db, c)
                cycle_service.recover(db)
            self.assertEqual(self.read()["status"], expected)
        self.assertFalse(self.service.run_next())
        self.assertFalse(self.calls)
        self.visit.assert_not_called()

    def test_source_change_during_review_prevents_execution_and_publication(self):
        def change(phase, user, data):
            if phase == "review":
                with self.ws.transaction(write=True) as db:
                    db.execute("UPDATE designs SET revision=revision+1 WHERE id='req'")
        self.hook = change
        self.start()
        self.run_once("stale")
        self.visit.assert_not_called()
        with self.ws.transaction() as db:
            self.assertFalse(list(store.candidates(db, self.pid)))

    def test_publication_and_binding_are_atomic(self):
        self.start()
        original = delegate_scope.publish
        def fail(*args):
            original(*args)
            raise Conflict("模拟发布中断")
        with patch.object(delegate_scope, "publish", side_effect=fail):
            self.run_once("blocked")
        with self.ws.transaction() as db:
            self.assertFalse(list(store.candidates(db, self.pid)))
        self.visit.assert_not_called()
        self.action("retry")
        self.run_once("awaiting_signoff")
        self.assertEqual(len(self.calls), 4)
