"""Offline command, recovery, and accounting contracts for the personal controller."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from apps.api.app.personal import agent_store as store
from apps.api.app.personal.agent_budget import charge, reserve
from apps.api.app.personal.agent_service import AgentService, recover
from apps.api.app.personal.agent_signals import AgentPause
from apps.api.app.personal.provider import ModelError
from apps.api.app.personal.storage import Conflict, Workspace


class TaskTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.ws = Workspace(Path(directory.name))
        self.service = AgentService(self.ws)
        with self.ws.transaction(write=True) as db:
            db.execute("INSERT INTO models VALUES('model','fixture','https://example.com/v1','external',1,'now')")
            db.execute("INSERT INTO agent_capabilities(model_id,tools,message) VALUES('model',1,'tested')")
        self.start = store.Start(project="project A", message="review scope", max_calls=2)

    def detail(self, tid):
        with self.ws.transaction() as db:
            return store.detail(db, tid)

    def create(self):
        return self.service.dispatch("create-key", self.start)["id"]

    def action(self, tid, key, action, **extra):
        revision = self.detail(tid)["revision"]
        return self.service.dispatch(key, store.Action(action=action, revision=revision, **extra), tid)

    def running(self, tid):
        with self.ws.transaction(write=True) as db:
            store.state(db, tid, "running")
            return dict(db.execute("SELECT * FROM agent_tasks WHERE id=?", (tid,)).fetchone())

    def test_duplicate_command_and_stale_or_mismatched_input_are_atomic(self):
        tid = self.create()
        self.assertEqual(self.create(), tid)
        with self.assertRaises(Conflict):
            self.service.dispatch("create-key", self.start.model_copy(update={"project": "project B"}))
        self.action(tid, "stop-key", "stop")
        with self.assertRaises(Conflict):
            self.service.dispatch("stale-key", store.Message(message="follow up", revision=1), tid)
        record = self.detail(tid)
        self.assertEqual([m["content"] for m in record["messages"]], [self.start.message])
        self.assertEqual(record["status"], "stopped")
        with self.ws.transaction() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM projects").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM commands").fetchone()[0], 2)

    def test_roles_must_support_tools_before_creating_task_or_project(self):
        with self.ws.transaction(write=True) as db:
            db.execute("DELETE FROM agent_capabilities")
        with self.assertRaises(Conflict):
            self.create()
        with self.ws.transaction() as db:
            self.assertFalse(store.summaries(db))
            self.assertFalse(db.execute("SELECT * FROM projects").fetchall())

    def test_roles_share_reservations_and_recent_stop_is_not_overridden(self):
        tid = self.create()
        task = self.running(tid)
        body = {"messages": []}
        with charge(self.ws, task, "controller", body) as controller:
            with charge(self.ws, task, "analyst", body) as analyst:
                with charge(self.ws, task, "generator", body) as generator:
                    self.assertEqual(self.detail(tid)["budget"]["reserved_calls"], 3)
                    generator({"total_tokens": 9}, "test")
                self.action(tid, "stop-key", "stop")
                with self.ws.transaction(write=True) as db, self.assertRaises(AgentPause):
                    reserve(db, task, "controller", body)
                with self.assertRaises(Conflict):
                    self.action(tid, "resume-too-soon", "resume")
                analyst({"total_tokens": 12}, "test")
            controller({"total_tokens": 8}, "test")
        self.service._complete(task, "ready", answer="late")
        record = self.detail(tid)
        self.assertEqual(record["status"], "stopped")
        self.assertEqual(len(record["messages"]), 1)
        self.assertEqual(record["budget"]["used_tokens"], 29)
        self.assertEqual(record["budget"]["reserved_calls"], 0)
        self.action(tid, "resume-key", "resume")
        self.assertEqual(self.detail(tid)["status"], "queued")

    def test_crash_after_dispatch_is_unknown_but_unsent_task_resumes(self):
        unknown = self.create()
        safe = self.service.dispatch("second-key", self.start)["id"]
        task = self.running(unknown)
        self.running(safe)
        with self.ws.transaction(write=True) as db:
            reserve(db, task, "controller", {"messages": []})
        with self.ws.transaction(write=True) as db:
            recover(db)
            recover(db)
        self.assertEqual(self.detail(unknown)["status"], "unknown")
        self.assertEqual(self.detail(unknown)["budget"]["reserved_calls"], 1)
        self.assertEqual(self.detail(safe)["status"], "queued")
        with patch.object(self.service, "_turn", return_value="completed without network") as turn:
            self.assertTrue(self.service.process_next())
            self.assertFalse(self.service.process_next())
            self.assertEqual(turn.call_args.args[0]["id"], safe)
        self.assertEqual(self.detail(safe)["messages"][-1]["role"], "assistant")
        self.action(unknown, "retry-key", "retry")
        self.assertEqual(self.detail(unknown)["budget"]["reserved_calls"], 1)

    def test_unsettled_call_preserves_safe_diagnosis_without_requeue(self):
        tid = self.create()

        def fail(task):
            with charge(self.ws, task, "controller", {"messages": []}):
                raise ModelError("等待模型响应头超时。结果未知，可能已计费。不会自动重发。", unknown=True)

        with patch.object(self.service, "_turn", side_effect=fail) as turn:
            self.assertTrue(self.service.process_next())
            self.assertFalse(self.service.process_next())
            turn.assert_called_once()
        detail = self.detail(tid)
        self.assertEqual(detail["status"], "unknown")
        self.assertIn("响应头超时", detail["error"])
        self.assertEqual(detail["budget"]["reserved_calls"], 1)

    def test_old_budget_pause_stays_idle_until_resumed(self):
        tid = self.create()
        with self.ws.transaction(write=True) as db:
            store.state(db, tid, "budget", "旧额度不足")
            recover(db)
        current = self.detail(tid)
        self.assertEqual(current["status"], "stopped")
        self.assertIsNone(current["error"])
        self.assertFalse(self.service.process_next())
        resumed = self.action(tid, "resume-without-top-up", "resume")
        self.assertEqual(resumed["turn_id"], current["messages"][0]["id"])
        self.assertEqual(self.detail(tid)["status"], "queued")

    def test_uncapped_calls_record_real_usage_without_estimating_unreported_tokens(self):
        tid = self.create()
        task = self.running(tid)
        body = {"messages": [{"role": "user", "content": "统计实际用量"}]}
        with charge(self.ws, task, "controller", body) as settle:
            self.assertEqual(self.detail(tid)["budget"]["reserved_tokens"], 0)
            settle({}, "test")
        self.assertEqual(self.detail(tid)["budget"]["used_tokens"], 0)
        with charge(self.ws, task, "generator", body) as settle:
            settle({"prompt_tokens": 21, "completion_tokens": 8200}, "test")
        self.assertEqual(self.detail(tid)["budget"]["used_tokens"], 8221)
        self.assertEqual(self.detail(tid)["budget"]["used_calls"], 2)

    def test_upgrade_replays_previously_settled_capped_calls_only_for_same_input(self):
        tid = self.create()
        task = self.running(tid)
        roles = {"controller": 4096, "analyst": 4096, "generator": 5600}
        body = {"model": "external", "messages": [{"role": "user", "content": "查订单"}]}
        for role, old_limit in roles.items():
            with charge(self.ws, task, role, body | {"max_tokens": old_limit}) as settle:
                settle.response = {"choices": [{"message": {"content": role, "role": "assistant"}}]}
                settle({"total_tokens": 10}, "test")
        with self.ws.transaction(write=True) as db:
            recover(db)
            db.execute("UPDATE agent_tasks SET attempt='next' WHERE id=?", (tid,))
        task = self.running(tid)
        for role in roles:
            with charge(self.ws, task, role, body | {"stream": False}) as receipt:
                self.assertEqual(receipt.replay["choices"][0]["message"]["content"], role)
        self.assertEqual(self.detail(tid)["budget"]["used_calls"], 3)
        with charge(self.ws, task, "controller", body | {"messages": []}) as other:
            self.assertIsNone(other.replay)
            other({"total_tokens": 1}, "test")
        self.assertEqual(self.detail(tid)["budget"]["used_tokens"], 31)

    def test_durable_reply_can_be_replayed_without_reserving_a_second_call(self):
        tid = self.create()
        task = self.running(tid)
        body = {"messages": []}
        with charge(self.ws, task, "controller", body) as settle:
            settle.response = {"choices": [{"message": {"content": "saved", "role": "assistant"}}]}
            settle({"total_tokens": 7}, "test")
        with self.ws.transaction(write=True) as db:
            recover(db)
            db.execute("UPDATE agent_tasks SET attempt='next' WHERE id=?", (tid,))
        task = self.running(tid)
        with charge(self.ws, task, "controller", body | {"stream": False}) as receipt:
            self.assertEqual(receipt.replay["choices"][0]["message"]["content"], "saved")
        self.assertEqual(self.detail(tid)["budget"]["used_calls"], 1)
        self.service._complete(task, "failed", error="invalid response")
        self.action(tid, "retry-key", "retry")
        with self.ws.transaction() as db:
            self.assertIsNone(db.execute("SELECT response FROM agent_calls WHERE task_id=?", (tid,)).fetchone()[0])
        self.assertEqual(self.detail(tid)["budget"]["used_calls"], 1)
