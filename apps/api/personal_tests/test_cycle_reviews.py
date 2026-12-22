"""Two independent model streams using only an anonymous cycle summary."""
import json
import socket
import tempfile
import threading
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

import httpx

from apps.api.app.personal import cycle_quality, cycle_reviews, provider
from apps.api.app.personal.storage import Workspace
from apps.api.personal_tests.test_cycle_quality import case, result
from apps.api.personal_tests.test_node_stream import token


class CycleReviewTests(unittest.TestCase):
    def setUp(self):
        self.ws = Workspace(Path(self.enterContext(tempfile.TemporaryDirectory())))
        with self.ws.transaction(write=True) as db:
            db.execute("INSERT INTO models VALUES('analysis','test','https://example.com/v1','reviewer',0,'now')")
            db.execute("INSERT INTO models VALUES('other','test','https://other.invalid/v1','active',1,'now')")
        self.read = self.enterContext(patch.object(provider, "read_key", return_value="private-credential"))
        self.enterContext(patch.object(socket, "getaddrinfo", return_value=[
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.1.2.3", 443))]))
        self.send = self.enterContext(patch.object(httpx.HTTPTransport, "handle_request"))
        self.run_data = dict(id="private-run", kind="regression", triage_id="triage", priority=["private-id"],
                             results=[result("private-id", "passed")], build="private-build",
                             started_at="start", finished_at="end", notes=[])
        self.cycle = dict(id="private-cycle", title="private-title", build="private-build", environment="qa",
                          parallel_review=True, _model="analysis", origin="https://private-origin.invalid",
                          cases=[case("private-id")], runs=[self.run_data], issues=[])
        self.events = []

    def review(self):
        return cycle_reviews.review(self.ws, self.cycle, self.run_data, lambda **e: self.events.append(e))

    def test_parallel_isolation_and_anonymous_minimal_input(self):
        joined = threading.Barrier(2, timeout=8)
        requests = []
        observed = []

        def wire(name):
            yield token(name + "分析", reasoning_content="hidden-thought")
            joined.wait()
            observed.append([e for e in self.events if e["kind"] == "output.delta"])
            joined.wait()
            yield token("<think>hidden-text</think>private-credential完成", "stop")

        def handle(request):
            data = json.loads(request.content)
            requests.append(data)
            name = "归因" if "断言失败" in data["messages"][0]["content"] else "覆盖"
            return httpx.Response(200, content=wire(name))

        before = deepcopy(self.cycle)
        self.send.side_effect = handle
        notes = self.review()
        self.assertEqual(self.cycle, before)
        self.assertEqual(len(observed), 2)
        for partial in observed:
            self.assertEqual({e["text"] for e in partial}, {"归因分析", "覆盖分析"})
        self.assertEqual(self.send.call_count, 2)
        self.read.assert_called_once_with("analysis")
        for body in requests:
            self.assertTrue({"max_tokens", "max_completion_tokens", "max_output_tokens"}.isdisjoint(body))
            self.assertTrue(body["stream"])
            self.assertEqual(body["model"], "reviewer")
            self.assertNotIn("tools", body)
            self.assertNotIn("private", str(body))
            self.assertNotIn("文章修改", str(body))
            self.assertEqual(json.loads(body["messages"][1]["content"])["cases"], [
                dict(index=1, mode="http", priority=True, planned=2, status="passed", assertions=["passed", "passed"])])
        self.assertIn("归因分析[已隐藏]完成", notes[0])
        self.assertIn("覆盖分析[已隐藏]完成", notes[1])
        for private in ("hidden-thought", "hidden-text", "private-credential"):
            self.assertNotIn(private, str(self.events) + str(notes))
        ids = {e["activity_id"] for e in self.events}
        self.assertEqual(len(ids), 2)
        for identifier in ids:
            events = [e for e in self.events if e["activity_id"] == identifier]
            self.assertEqual({e["parent_activity_id"] for e in events}, {"private-run"})
            self.assertEqual({e["role"] for e in events}, {"analyst"})
            self.assertEqual(len({e["label"] for e in events}), 1)
            self.assertEqual(events[0]["kind"], "activity.started")
            self.assertEqual(json.loads(events[1]["detail"]), dict(requires=["triage"]))
            self.assertEqual(events[-1]["kind"], "activity.completed")
            delta, final = [e for e in events if e["kind"].startswith("output.")]
            self.assertEqual(delta["item_id"], final["item_id"])
            self.assertTrue(final["text"].startswith(delta["text"]))

    def test_one_failure_is_not_retried_and_does_not_change_release_evidence(self):
        def handle(request):
            data = json.loads(request.content)
            if "断言失败" in data["messages"][0]["content"]:
                raise httpx.ReadTimeout("private-transport-error")
            return httpx.Response(200, content=token("仅供参考", "stop"))

        self.send.side_effect = handle
        self.run_data["notes"] = notes = self.review()
        self.assertEqual(self.send.call_count, 2)
        self.assertIn("结果未知", notes[0])
        self.assertIn("仅供参考", notes[1])
        self.assertNotIn("private-transport-error", str(self.events) + str(notes))
        self.assertEqual(sum(e["kind"] == "activity.failed" for e in self.events), 1)
        self.assertTrue(cycle_quality.make_report(self.cycle, self.run_data)["eligible"])

    def test_disabled_or_missing_authorized_model_does_not_call_another_provider(self):
        self.cycle.update(parallel_review=False)
        self.assertEqual(self.review(), [])
        self.assertFalse(self.events)
        self.cycle.update(parallel_review=True, _model="missing")
        notes = self.review()
        self.assertEqual(len(notes), 2)
        self.assertEqual(sum(e["kind"] == "activity.failed" for e in self.events), 2)
        self.read.assert_not_called()
        self.send.assert_not_called()

    def test_unexpected_tool_call_is_never_executed_or_relayed(self):
        def handle(request):
            return httpx.Response(200, content=token(None, "tool_calls", tool_calls=[
                dict(index=0, id="t", type="function", function=dict(name="sign", arguments='{"name":"secret-name"}'))]))

        self.send.side_effect = handle
        notes = self.review()
        self.assertEqual(self.send.call_count, 2)
        self.assertEqual(sum(e["kind"] == "activity.failed" for e in self.events), 2)
        self.assertNotIn("secret-name", str(notes) + str(self.events))
        self.assertFalse(any(e["kind"] == "tool.started" for e in self.events))
