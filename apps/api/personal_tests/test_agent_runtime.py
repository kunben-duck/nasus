"""Offline integration tests: only the DNS and HTTP boundaries are replaced."""
import json
import socket
import tempfile
import threading
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import httpx
from langchain_core.tools import tool

from apps.api.app.personal import agent_model, agent_runtime, agent_tools, provider, storage
from apps.api.app.personal.agent_signals import AgentPause


def call(name, **arguments):
    return {"role": "assistant", "content": None, "tool_calls": [{
        "id": "call-" + name, "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }]}


def names(body):
    return {item["function"]["name"] for item in body.get("tools", [])}


def delegates():
    calls = call("task", subagent_type="analyst", description="A")
    second = call("task", subagent_type="analyst", description="B")["tool_calls"][0]
    second["id"] = "other-call"
    calls["tool_calls"].append(second)
    return calls


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "agent.sqlite"
        self.models = {role: provider.ModelConfig(
            name=role, url="https://model.invalid/v1", model=role + "-model")
            for role in ("controller", "analyst", "generator")}
        self.keys = {role: role + "-secret" for role in self.models}
        self.queue = []
        self.sent = []
        self.events = []
        self.reads = []
        self.reserved = []
        self.settled = []
        self.local = threading.local()
        self.dns = self.enterContext(patch.object(socket, "getaddrinfo", return_value=[
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443))]))
        self.enterContext(patch.object(httpx.HTTPTransport, "handle_request",
                                       lambda transport, request: self.respond(request)))

        @tool
        def project_summary() -> str:
            """Summarize the current project."""
            self.reads.append("summary")
            return "private-evidence"

        self.tools = [project_summary]

    def respond(self, request):
        body = json.loads(request.content)
        self.sent.append((request, body, getattr(self.local, "active", None)))
        item = self.queue.pop(0)
        if isinstance(item, Exception):
            raise item
        if isinstance(item, httpx.Response):
            return item
        if callable(item):
            item = item(body)
        if isinstance(item, str):
            item = {"role": "assistant", "content": item}
        reason = "tool_calls" if item.get("tool_calls") else "stop"
        return httpx.Response(200, json={
            "model": body["model"] + "-served",
            "choices": [{"message": item, "finish_reason": reason}],
            "usage": {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8,
                      "private": "not-usage"},
        })

    @contextmanager
    def meter(self, role, body):
        self.reserved.append((role, body))
        self.local.active = (role, body)
        try:
            yield lambda usage, model: self.settled.append((role, usage, model))
        finally:
            self.local.active = None

    def turn(self, prompt="private-question", turn_id="t1", task_id="project", **overrides):
        args = dict(task_id=task_id, turn_id=turn_id, prompt=prompt, checkpoint_path=self.path,
                    models=self.models, resolve_key=self.keys.__getitem__, tools=self.tools, meter=self.meter,
                    emit=lambda kind, text: self.events.append((kind, text)))
        return agent_runtime.run_turn(**(args | overrides))

    def test_real_delegation_and_read_only_tools(self):
        self.queue.extend([
            call("task", subagent_type="analyst", description="private-assignment"),
            call("project_summary"),
            "private-analysis", "private-answer",
        ])
        self.assertEqual(self.turn("请委派分析员核查 private-question"), "private-answer")
        self.assertEqual(self.reads, ["summary"])
        roles = ["controller", "analyst", "analyst", "controller"]
        self.assertEqual(len(self.sent), len(roles))
        self.assertEqual(len(self.reserved), len(roles))
        for role, (request, body, active) in zip(roles, self.sent):
            self.assertEqual(active, (role, body))
            self.assertTrue({"max_tokens", "max_completion_tokens", "max_output_tokens"}.isdisjoint(body))
            self.assertEqual(request.headers["authorization"], "Bearer " + self.keys[role])
            self.assertEqual(request.url.path, "/v1/chat/completions")
            self.assertEqual(body["model"], self.models[role].model)
            system = [m["content"] for m in body["messages"] if m["role"] == "system"]
            self.assertIn("我是 nasus", str(system))
            allowed = {"project_summary", "task"} if role == "controller" else {"project_summary"}
            self.assertEqual(names(body), allowed)
            self.assertNotIn("general-purpose", str(body))
        self.assertIn("private-evidence", str(self.sent[2][1]["messages"]))
        self.assertIn("private-analysis", str(self.sent[3][1]["messages"]))
        self.assertNotIn("private-evidence", str(self.sent[3][1]["messages"]))
        usage = {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8}
        self.assertEqual(self.settled, [(r, usage, r + "-model-served") for r in roles])
        self.assertEqual({kind for kind, text in self.events}, {"step", "delegate", "tool"})
        self.assertNotIn("private-", str(self.events))
        self.assertNotIn("secret", str(self.events))

    def test_history_reopen_and_idempotency(self):
        self.queue.extend([call("project_summary"), "first", "second", "other"])
        self.assertEqual(self.turn(), "first")
        self.assertEqual(self.turn(), "first")
        self.assertEqual(self.turn("next", "t2"), "second")
        self.assertEqual(self.turn(), "first")
        self.assertEqual(self.turn(task_id="other"), "other")
        self.assertEqual(len(self.sent), 4)
        self.assertEqual(self.reads, ["summary"])
        history = self.sent[2][1]["messages"]
        self.assertEqual([m["content"] for m in history if m["role"] == "user"],
                         ["private-question", "next"])
        self.assertIn("first", str(history))
        self.assertNotIn("first", str(self.sent[3][1]["messages"]))

    def test_project_summary_with_real_project_tools(self):
        ws = storage.Workspace(self.path.parent / "sandbox")
        with ws.transaction(write=True) as db:
            pid = storage.project_id(db, "offline-project")
        tools = agent_tools.make_tools(ws, pid, lambda root: self.fail("unneeded source access"))
        self.queue.extend([call("task", subagent_type="analyst", description="summary"),
                           call("project_summary"), "analysis", "answer"])
        self.assertEqual(self.turn("请委派分析员查询当前项目", tools=tools), "answer")
        self.assertEqual(names(self.sent[0][1]), {t.name for t in tools} | {"task"})
        self.assertEqual(names(self.sent[1][1]), {t.name for t in tools})
        result = self.sent[2][1]["messages"][-1]
        self.assertEqual(result["role"], "tool")
        self.assertEqual(json.loads(result["content"])["project"], "offline-project")
        for key in self.keys.values():
            self.assertNotIn(key.encode(), self.path.read_bytes())

    def pause_before_tool(self):
        pause = AgentPause("stopped", "已停止")

        def emit(kind, text):
            if kind == "tool":
                raise pause

        self.queue.append(call("project_summary"))
        with self.assertRaises(AgentPause) as error:
            self.turn(emit=emit)
        self.assertIs(error.exception, pause)
        self.assertEqual(self.reads, [])
        self.assertEqual(len(self.sent), 1)

    def test_resume_pending_tool_in_same_turn(self):
        self.pause_before_tool()
        self.queue.append("continued")
        self.assertEqual(self.turn(), "continued")
        self.assertEqual(self.reads, ["summary"])
        history = self.sent[-1][1]["messages"]
        self.assertEqual([m["role"] for m in history if m["role"] != "system"],
                         ["user", "assistant", "tool"])
        self.assertEqual(history[-1]["content"], "private-evidence")

    def test_new_turn_abandons_pending_tool_with_valid_history(self):
        self.pause_before_tool()
        self.queue.append("different")
        self.assertEqual(self.turn("different question", "t2"), "different")
        self.assertEqual(self.reads, [])
        history = self.sent[-1][1]["messages"]
        self.assertEqual(history[-1]["content"], "different question")
        for i, message in enumerate(history):
            for tool_call in message.get("tool_calls", []):
                self.assertEqual(history[i + 1]["role"], "tool")
                self.assertEqual(history[i + 1]["tool_call_id"], tool_call["id"])

    def test_probe_requires_one_complete_native_round_trip(self):
        self.dns.return_value = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.1.2.3", 443))]
        self.queue.extend([call("check_receipt"), lambda body: body["messages"][-1]["content"]])
        result = agent_runtime.probe(self.models["controller"], "test")
        self.assertTrue(result["tools"])
        self.assertEqual(len(self.sent), 2)
        for request, body, _ in self.sent:
            self.assertTrue({"max_tokens", "max_completion_tokens", "max_output_tokens"}.isdisjoint(body))
            self.assertEqual(request.url.host, "10.1.2.3")
            self.assertEqual(request.extensions["sni_hostname"], "model.invalid")
        self.assertEqual(names(self.sent[0][1]), {"check_receipt"})
        self.assertNotIn("tools", self.sent[1][1])
        self.assertNotIn("tool_choice", self.sent[1][1])
        history = self.sent[1][1]["messages"]
        self.assertEqual([m["role"] for m in history], ["user", "assistant", "tool"])
        self.assertEqual(history[1]["tool_calls"][0]["function"]["name"], "check_receipt")
        self.assertEqual(history[-1]["tool_call_id"], "call-check_receipt")
        self.assertNotIn(history[-1]["content"], str(self.sent[0][1]))
        self.assertFalse(self.path.exists())

    def test_probe_rejects_missing_duplicate_wrong_or_malformed_calls_before_round_two(self):
        twice = call("check_receipt")
        twice["tool_calls"].append({**twice["tool_calls"][0], "id": "another"})
        malformed = call("check_receipt")
        malformed["tool_calls"][0]["function"]["arguments"] = "private-args"
        for first in ("private-text", twice, call("private-function"), call("check_receipt", extra=1), malformed):
            with self.subTest(first=first):
                self.sent.clear()
                self.queue.append(first)
                result = agent_runtime.probe(self.models["controller"], "test")
                self.assertFalse(result["tools"])
                self.assertIn("第一轮", result["message"])
                self.assertNotIn("private-", result["message"])
                self.assertEqual(len(self.sent), 1)

    def test_probe_rejects_wrong_or_partial_receipt_and_further_calls(self):
        def repeated(body):
            return {**call("check_receipt"), "content": body["messages"][-1]["content"]}

        for reply in ("private-wrong", lambda body: body["messages"][-1]["content"][:-1], repeated,
                      {"role": "user", "content": "private-malformed"}):
            with self.subTest(reply=reply):
                self.sent.clear()
                self.queue.extend([call("check_receipt"), reply])
                result = agent_runtime.probe(self.models["controller"], "test")
                self.assertFalse(result["tools"])
                self.assertIn("第二轮", result["message"])
                self.assertNotIn("private-", result["message"])
                self.assertNotIn(self.sent[1][1]["messages"][-1]["content"], result["message"])
                self.assertEqual(len(self.sent), 2)

    def test_probe_accepts_formatted_receipt_split_across_sse_events(self):
        def stream(deltas, reason):
            frames = [{"choices": [{"delta": delta}]} for delta in deltas]
            frames.append({"choices": [{"delta": {}, "finish_reason": reason}]})
            text = "".join("data: " + json.dumps(frame) + "\n\n" for frame in frames)
            return httpx.Response(200, headers={"Content-Type": "text/event-stream"}, text=text + "data: [DONE]\n\n")

        receipt = "0123456789abcdef"
        first = call("check_receipt")
        first["tool_calls"][0]["index"] = 0
        self.queue.extend([
            stream([first], "tool_calls"),
            stream([{"content": "回执为 **" + receipt[:8]}, {"content": receipt[8:] + "**。"}], "stop"),
        ])
        with patch.object(agent_model.secrets, "token_hex", return_value=receipt):
            result = agent_runtime.probe(self.models["controller"], "test")
        self.assertTrue(result["tools"])
        self.assertNotIn(receipt, result["message"])
        self.assertEqual(len(self.sent), 2)

    def test_probe_reports_which_round_was_truncated(self):
        for number, stage in enumerate(("第一轮", "第二轮"), start=1):
            with self.subTest(stage=stage):
                self.sent.clear()
                if number == 2:
                    self.queue.append(call("check_receipt"))
                self.queue.append(httpx.Response(200, json={"choices": [{
                    "message": {"role": "assistant", "content": "private-output"}, "finish_reason": "length",
                }]}))
                result = agent_runtime.probe(self.models["controller"], "test")
                self.assertFalse(result["tools"])
                self.assertIn(stage, result["message"])
                self.assertIn("截断", result["message"])
                self.assertNotIn("private-output", result["message"])
                self.assertEqual(len(self.sent), number)

    def test_probe_timeout_preserves_uncertainty_without_retrying_or_echoing_the_receipt(self):
        self.queue.extend([call("check_receipt"), httpx.ReadTimeout("private-error")])
        with self.assertRaisesRegex(provider.ModelError, "第二轮") as error:
            agent_runtime.probe(self.models["controller"], "test")
        self.assertTrue(error.exception.unknown)
        self.assertEqual(len(self.sent), 2)
        self.assertNotIn("private-error", str(error.exception))
        self.assertNotIn(self.sent[1][1]["messages"][-1]["content"], str(error.exception))

    def test_saved_http_gateway_preserves_protocol_for_both_tool_calls(self):
        config = provider.ModelConfig(name="gateway", model="chat", url="http://gateway.invalid/v1")
        self.dns.return_value = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.1.2.3", 80))]
        self.queue.extend([call("check_receipt"), lambda body: body["messages"][-1]["content"]])
        self.assertTrue(agent_runtime.probe(config, "test")["tools"])
        self.assertEqual(len(self.sent), 2)
        for request, body, _ in self.sent:
            self.assertIs(body["stream"], False)
            self.assertEqual(request.headers["accept"], "application/json")
            self.assertEqual(str(request.url), "http://10.1.2.3/v1/chat/completions")
            self.assertEqual(request.headers["host"], "gateway.invalid")
            self.assertNotIn("sni_hostname", request.extensions)

    def test_forced_sse_merges_indexed_tool_calls_and_settles_once(self):
        def chunk(delta, reason=None):
            return {"choices": [{"index": 0, "delta": delta, "finish_reason": reason}]}

        usage = {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8}
        frames = [
            chunk({"role": "assistant", "content": None, "tool_calls": [
                {"index": 0, "type": "function", "id": "call-",
                 "function": {"name": "project_", "arguments": "{"}},
                {"index": 1, "type": "function", "id": "call-b",
                 "function": {"name": "task", "arguments": '{"description":'}},
            ]}),
            chunk({"tool_calls": [
                {"index": 1, "function": {"arguments": '"核查"}'}},
                {"index": 0, "id": "a", "function": {"name": "summary", "arguments": "}"}},
            ]}),
            chunk({}, "tool_calls"),
            {"model": "served-model", "choices": [], "usage": usage},
        ]
        data = "".join("data: " + json.dumps(frame) + "\n\n" for frame in frames)
        self.queue.append(httpx.Response(200, headers={"Content-Type": "text/event-stream"},
                                         text=data + "data: [DONE]\n\n"))
        result = agent_model._complete(self.models["controller"], self.keys["controller"],
                                       {"messages": []}, "controller", self.meter)
        self.assertEqual([(t["id"], t["name"], t["args"]) for t in result.tool_calls], [
            ("call-a", "project_summary", {}), ("call-b", "task", {"description": "核查"}),
        ])
        self.assertEqual(len(self.sent), 1)
        self.assertIs(self.sent[0][1]["stream"], False)
        self.assertEqual(self.settled, [("controller", usage, "served-model")])

    def test_forced_sse_length_rejects_even_well_formed_tool_arguments(self):
        delta = call("project_summary")
        delta["tool_calls"][0]["index"] = 0
        frame = {"choices": [{"index": 0, "delta": delta, "finish_reason": "length"}]}
        self.queue.append(httpx.Response(200, headers={"Content-Type": "text/event-stream"},
                                         text="data: " + json.dumps(frame) + "\n\ndata: [DONE]\n\n"))
        with self.assertRaises(provider.ModelError) as error:
            agent_model._complete(self.models["controller"], self.keys["controller"],
                                  {"messages": []}, "controller", self.meter)
        self.assertFalse(error.exception.unknown)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(len(self.settled), 1)

    def test_network_restrictions_and_uncertain_result(self):
        self.dns.return_value.append((socket.AF_INET, 1, 6, "", ("127.0.0.1", 443)))
        with self.assertRaises(provider.ModelError):
            self.turn()
        self.assertFalse(self.sent)
        self.reserved.clear()
        self.dns.return_value.pop()
        self.queue.extend([
            httpx.Response(307, headers={"Location": "https://unexpected.invalid"}),
            httpx.ReadTimeout("private-message"),
        ])
        for unknown in (False, True):
            with self.assertRaises(provider.ModelError) as error:
                self.turn()
            self.assertEqual(error.exception.unknown, unknown)
            self.assertNotIn("private-", str(error.exception))
        self.assertEqual(len(self.sent), 2)
        for req, body, active in self.sent:
            self.assertEqual(req.url.host, "8.8.8.8")
            self.assertEqual(req.headers["host"], "model.invalid")
            self.assertEqual(req.extensions["sni_hostname"], "model.invalid")
        self.assertEqual(len(self.reserved), 2)
        self.assertFalse(self.settled)

    def test_analyst_budget_pause_propagates(self):
        pause = AgentPause("budget", "额度不足")

        @contextmanager
        def budget(role, body):
            if role == "analyst":
                raise pause
            with self.meter(role, body) as settle:
                yield settle

        self.queue.extend([call("task", subagent_type="analyst", description="investigate"),
                           "analysis", "answer"])
        with self.assertRaises(AgentPause) as error:
            self.turn(meter=budget)
        self.assertIs(error.exception, pause)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.turn(), "answer")
        self.assertEqual([s[0] for s in self.settled], ["controller", "analyst", "controller"])

    def test_malformed_call_is_settled_without_executing_or_leaking_arguments(self):
        bad = call("project_summary")
        bad["tool_calls"][0]["function"]["arguments"] = "private-invalid"
        self.queue.append(bad)
        with self.assertRaises(provider.ModelError) as error:
            self.turn()
        self.assertFalse(error.exception.unknown)
        self.assertNotIn("private-", str(error.exception))
        self.assertFalse(self.reads)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(len(self.settled), 1)

    def test_connect_failure_is_known_and_never_retried(self):
        self.queue.append(httpx.ConnectError("private-connect-error"))
        with self.assertRaises(provider.ModelError) as error:
            self.turn()
        self.assertFalse(error.exception.unknown)
        self.assertNotIn("private-", str(error.exception))
        self.assertEqual(len(self.sent), 1)
        self.assertFalse(self.settled)

    def test_unavailable_tool_calls_never_run(self):
        for i, bad in enumerate((call("execute", command="private-command"),
                                 call("read_file", file_path="private-path"),
                                 call("task", subagent_type="general-purpose", description="test"))):
            with self.subTest(i=i):
                self.queue.append(bad)
                with self.assertRaises(provider.ModelError) as error:
                    self.turn(task_id=str(i))
                self.assertNotIn("private-", str(error.exception))
                self.assertEqual(len(self.sent), i + 1)
        self.assertNotIn("private-", str(self.events))
        self.assertFalse(self.reads)

    def test_analyst_has_no_recursive_task(self):
        self.queue.extend([call("task", subagent_type="analyst", description="first"),
                           call("task", subagent_type="analyst", description="nested")])
        with self.assertRaises(provider.ModelError):
            self.turn()
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(names(self.sent[-1][1]), {"project_summary"})

    def test_settled_response_replay_skips_http_and_second_charge(self):
        responses = {}
        charged = []
        pause = AgentPause("stopped", "响应入账后中止")

        @contextmanager
        def ledger(role, body):
            fingerprint = json.dumps([role, body], sort_keys=True)

            def settle(usage, served):
                charged.append((usage, served))
                responses[fingerprint] = {"choices": settle.response["choices"]}
                raise pause

            settle.replay = responses.get(fingerprint)
            yield settle

        self.queue.append("saved")
        with self.assertRaises(AgentPause) as error:
            self.turn(meter=ledger)
        self.assertIs(error.exception, pause)
        self.dns.side_effect = AssertionError("no DNS on replay")
        self.assertEqual(self.turn(meter=ledger), "saved")
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(len(charged), 1)

    def test_parallel_delegations_share_only_the_analyst_role(self):
        both = threading.Barrier(2, timeout=5)

        def analyst(body):
            both.wait()
            return "evidence-" + body["messages"][-1]["content"]

        self.queue.extend([delegates(), analyst, analyst, "answer"])
        self.assertEqual(self.turn(), "answer")
        self.assertEqual([s[0] for s in self.settled], ["controller", "analyst", "analyst", "controller"])
        replies = {m["tool_call_id"]: m["content"] for m in self.sent[-1][1]["messages"]
                   if m["role"] == "tool"}
        self.assertEqual(replies, {"call-task": "evidence-A", "other-call": "evidence-B"})

    def test_new_turn_after_partial_parallel_pause_keeps_completed_sibling(self):
        pause = AgentPause("budget", "额度不足")
        completed = threading.Event()

        @contextmanager
        def budget(role, body):
            if role == "analyst" and body["messages"][-1]["content"] == "B":
                completed.wait(timeout=5)
                raise pause
            with self.meter(role, body) as settle:
                yield settle
            if role == "analyst":
                completed.set()

        self.queue.extend([delegates(), "evidence-A", "answer"])
        with self.assertRaises(AgentPause) as error:
            self.turn(meter=budget)
        self.assertIs(error.exception, pause)
        self.assertEqual(self.turn("next", "t2"), "answer")
        replies = [(m["tool_call_id"], m["content"]) for m in self.sent[-1][1]["messages"]
                   if m["role"] == "tool"]
        self.assertEqual(len(replies), 2)
        self.assertEqual(replies[0], ("call-task", "evidence-A"))
        self.assertEqual(replies[1][0], "other-call")
        self.assertIn("中止", replies[1][1])

    def test_explicit_delegation_even_when_tool_choice_was_ignored(self):
        self.queue.extend(["只是假称已委派", "核查结果", "汇总", "直接回答"])
        self.assertEqual(self.turn("请委派给分析员核查，不要实际执行"), "汇总")
        self.assertEqual(self.sent[0][1]["tool_choice"]["function"]["name"], "task")
        self.assertEqual(self.sent[1][1]["model"], "analyst-model")
        self.assertNotIn("只是假称", str(self.sent[2][1]))
        self.assertEqual(self.turn("不要委派，直接回答", "t2"), "直接回答")
        self.assertNotIn("tool_choice", self.sent[3][1])

    def test_unknown_analyst_result_does_not_trigger_a_retry(self):
        self.queue.extend([call("task", subagent_type="analyst", description="test"),
                           httpx.ReadError("private-error")])
        with self.assertRaises(provider.ModelError) as error:
            self.turn()
        self.assertTrue(error.exception.unknown)
        self.assertNotIn("private", str(error.exception))
        self.assertEqual(len(self.sent), 2)
        self.assertEqual(len(self.settled), 1)

    def test_product_name_does_not_change_quoted_terms_or_conversation_history(self):
        question = "你叫什么？保留原文中的 Agent、AI 和 OpenAI。"
        answer = "我是 nasus。原文是“Agent、AI 和 OpenAI”。"
        self.queue.extend([answer, "可以继续。"])
        self.assertEqual(self.turn(question), answer)
        self.turn("继续", turn_id="t2")
        history = self.sent[-1][1]["messages"]
        self.assertIn(question, [m["content"] for m in history if m["role"] == "user"])
        self.assertIn(answer, [m["content"] for m in history if m["role"] == "assistant"])
        self.assertIn(("step", "nasus 分析任务"), self.events)

    def test_controller_cannot_claim_test_execution_or_confirmation(self):
        self.queue.extend(["我已执行全部用例并确认成功。", "我已帮你确认范围。", "已确认的用例有 3 条。"])
        self.assertIn("仅支持只读", self.turn())
        self.assertIn("仅支持只读", self.turn(turn_id="t2"))
        self.assertEqual(self.turn(turn_id="t3"), "已确认的用例有 3 条。")
        self.queue.append("nasus 执行了全部测试。")
        self.assertIn("仅支持只读", self.turn(turn_id="t4"))
        self.assertNotIn("我已", str(self.sent[-1][1]["messages"]))
