"""End-to-end personal workers, concurrent Deep Agents and durable node output."""
import json
import socket
import threading
import unittest
from unittest.mock import patch

import httpx

from apps.api.app.personal import agent_store, node_output, node_store, provider
from apps.api.app.personal.agent_service import recover
from apps.api.personal_tests import test_agent_tasks as fixture
from apps.api.personal_tests.test_agent_runtime import call, delegates
from apps.api.personal_tests.test_node_stream import token


def reply(message):
    return httpx.Response(200, json={"choices": [{"message": message,
        "finish_reason": "tool_calls" if message.get("tool_calls") else "stop"}]})


class NodeOutputTests(unittest.TestCase):
    def setUp(self):
        self.flow = fixture.TaskTests()
        self.addCleanup(self.flow.doCleanups)
        self.flow.setUp()
        self.tid = self.flow.create()
        self.enterContext(patch.object(provider, "read_key", return_value="fake-credential"))
        self.enterContext(patch.object(socket, "getaddrinfo", return_value=[
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.1.2.3", 443))]))
        self.send = self.enterContext(patch.object(httpx.HTTPTransport, "handle_request"))

    def rows(self):
        with self.flow.ws.transaction() as db:
            return node_store.events(db, self.tid)

    def run_step(self):
        self.assertTrue(self.flow.service.process_next())
        return self.flow.detail(self.tid)

    def test_parallel_review_is_explicit_and_scoped_to_one_turn(self):
        both = threading.Barrier(2, timeout=6)
        assignments = []
        self.flow.action(self.tid, "stop-initial", "stop")
        cmd = agent_store.Start(project="project A", message="评审 80 字标题上限", parallel_review=True)
        self.tid = self.flow.service.dispatch("review-key", cmd)["id"]

        def respond(request):
            body = json.loads(request.content)
            tools = {t["function"]["name"] for t in body["tools"]}
            messages = body["messages"]
            if "task" not in tools:
                assignments.append(messages[-1]["content"])
                self.assertNotIn("design_tests", tools)
                both.wait()
                return reply({"role": "assistant", "content": "已核对当前范围"})
            self.assertEqual(sum(m["role"] == "tool" for m in messages), 2)
            return reply({"role": "assistant", "content": "评审汇总"})

        self.send.side_effect = respond
        result = self.run_step()
        self.assertEqual(result["status"], "ready", (result["error"], assignments))
        self.assertEqual(self.send.call_count, 3)
        self.assertEqual(len(set(assignments)), 2)
        rows = self.rows()
        join, = [e for e in rows if e["kind"] == "activity.dependencies" and e["role"] == "reviewer"]
        branches = {e["activity_id"] for e in rows if e["role"] == "analyst"}
        self.assertEqual(set(json.loads(join["detail"])["requires"]), branches)
        self.assertEqual([e["kind"] for e in rows if e["role"] == "reviewer" and e["kind"].startswith("activity.")],
                         ["activity.pending", "activity.dependencies", "activity.started", "activity.completed"])
        completed = [e["seq"] for e in rows if e["kind"] == "activity.completed" and e["role"] == "analyst"]
        self.assertLess(join["seq"], min(completed))
        started = next(e["seq"] for e in rows if e["kind"] == "activity.started" and e["role"] == "reviewer")
        self.assertGreater(started, max(completed))
        self.assertNotIn("review_", str(rows))
        for brief in assignments:
            self.assertIn("80 字标题", brief)
            self.assertIn("project A", brief)
        self.assertEqual({e["label"] for e in self.rows() if e["role"] == "analyst"}, {"需求质量", "用例覆盖"})
        self.send.side_effect = None
        self.send.return_value = reply({"role": "assistant", "content": "下一轮"})
        self.flow.service.dispatch("next-turn", agent_store.Message(
            message="解释一下", revision=result["revision"]), self.tid)
        self.assertEqual(self.run_step()["status"], "ready")
        self.assertEqual(self.send.call_count, 4)

    def test_concurrent_siblings_nested_tool_and_visible_deltas_before_completion(self):
        both = threading.Barrier(2, timeout=6)
        observed = []

        def chunks(name):
            yield token(name + "首段", reasoning_content="private-reason")
            both.wait()
            observed.append(self.rows())
            both.wait()
            yield token("结束", "stop")

        def respond(request):
            body = json.loads(request.content)
            self.assertTrue(body["stream"])
            tools = {t["function"]["name"] for t in body["tools"]}
            last = body["messages"][-1]
            if "task" in tools:
                if last["role"] == "user":
                    return reply(delegates())
                return reply({"role": "assistant", "content": "<think>private</think>汇总 fake-credential"})
            if last["role"] == "user" and last["content"] == "A":
                return reply(call("project_summary"))
            name = "A" if last["role"] == "tool" else "B"
            return httpx.Response(200, content=chunks(name))

        self.send.side_effect = respond
        detail = self.run_step()
        self.assertEqual(detail["status"], "ready", detail["error"])
        self.assertEqual(detail["budget"]["used_calls"], 5)
        self.assertEqual(self.send.call_count, 5)
        self.assertEqual(detail["messages"][-1]["content"], "汇总 [已隐藏]")
        self.assertEqual(len(observed), 2)
        for partial in observed:
            self.assertEqual({e["text"] for e in partial if e["kind"] == "output.delta"}, {"A首段", "B首段"})
            self.assertNotIn("output.completed", [e["kind"] for e in partial])
        rows = self.rows()
        root = rows[0]["activity_id"]
        self.assertEqual((rows[-1]["activity_id"], rows[-1]["kind"]), (root, "activity.completed"))
        self.assertEqual({e["turn_id"] for e in rows}, {detail["turn_id"]})
        self.assertEqual(len({e["run_id"] for e in rows}), 1)
        analysts = [e for e in rows if e["role"] == "analyst" and e["kind"] == "activity.started"]
        self.assertEqual(len(analysts), 2)
        self.assertEqual(len({e["label"] for e in analysts}), 2)
        tool, = [e for e in rows if e["kind"] == "tool.completed"]
        self.assertIn("需求 0 条", tool["text"])
        for analyst in analysts:
            self.assertEqual(analyst["parent_activity_id"], root)
            output = [e for e in rows if e["activity_id"] == analyst["activity_id"]]
            delta, final = [e for e in output if e["kind"].startswith("output.")]
            self.assertEqual(delta["item_id"], final["item_id"])
            self.assertEqual(final["text"], delta["text"] + "结束")
            if final["text"].startswith("A"):
                self.assertEqual(tool["parent_activity_id"], analyst["activity_id"])
        for private in ("private", "fake-credential", "project A", "review scope"):
            self.assertNotIn(private, str(rows))

    def test_disconnect_then_explicit_retry_retains_both_attempts(self):
        self.send.side_effect = [
            httpx.Response(200, content=token("收到首段")),
            reply({"role": "assistant", "content": "重试后完成"}),
        ]
        self.assertEqual(self.run_step()["status"], "unknown")
        self.assertFalse(self.flow.service.process_next())
        self.assertEqual(self.send.call_count, 1)
        old = self.rows()
        self.assertEqual(old[-1]["kind"], "activity.unknown")
        self.flow.action(self.tid, "retry-original", "retry")
        self.assertEqual(self.run_step()["status"], "ready")
        rows = self.rows()
        self.assertEqual(old, rows[:len(old)])
        self.assertEqual(len({e["run_id"] for e in rows}), 2)
        self.assertEqual(len({e["turn_id"] for e in rows}), 1)
        self.assertEqual(rows[-1]["kind"], "activity.completed")

    def test_stop_prevents_late_publishing(self):
        def chunks():
            yield token("当前进展")
            self.flow.action(self.tid, "stop-during-call", "stop")
            yield token("迟到的正文", "stop")

        self.send.return_value = httpx.Response(200, content=chunks())
        result = self.run_step()
        self.assertIn(result["status"], ("stopped", "unknown"))
        rows = self.rows()
        self.assertEqual(rows[-1]["kind"], "activity.stopped")
        self.assertNotIn("迟到的正文", str(rows))
        self.assertEqual(self.send.call_count, 1)

    def test_restart_ends_previous_node_before_resuming(self):
        task = self.flow.running(self.tid)
        with self.flow.ws.transaction(write=True) as db:
            node_store.append(db, task, activity_id="root", parent_activity_id=None, label="nasus",
                              role="controller", kind="activity.started")
            recover(db)
        self.assertEqual(self.rows()[-1]["kind"], "activity.stopped")
        self.send.return_value = reply({"role": "assistant", "content": "继续完成"})
        self.assertEqual(self.run_step()["status"], "ready")
        self.assertEqual(len({e["run_id"] for e in self.rows()}), 2)

    def test_redaction_and_scope_cleanup(self):
        events = []
        recorder = node_output.Recorder("root", lambda **e: events.append(e))
        recorder.protect("example-value")
        with recorder.bind(), node_output.activity("analyst", "核查"):
            with node_output.message() as item:
                item.complete("task-status\n密码：不可见\nBearer private\n<think>隐藏</think>example-value")
        self.assertEqual(events[1]["text"], "task-status\n[已隐藏]\n[已隐藏]\n[已隐藏]")
        self.assertFalse(node_output.wants_stream())
        node_output.publish("progress", "outside worker")
        self.assertEqual(events[-1]["kind"], "activity.completed")
