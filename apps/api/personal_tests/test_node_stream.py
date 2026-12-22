"""Offline checks at the HTTP boundary of a live personal task."""
import json
import socket
import unittest
from contextlib import contextmanager
from itertools import count
from unittest.mock import Mock, patch

import httpx

from apps.api.app.personal import agent_model, node_output, provider


def frame(data):
    return ("data: " + json.dumps(data, ensure_ascii=False) + "\r\n\r\n").encode()


def token(text, finish=None, **extra):
    return frame({"choices": [{"delta": {"content": text, **extra}, "finish_reason": finish}]})


class NodeStreamTests(unittest.TestCase):
    def setUp(self):
        self.config = provider.ModelConfig(name="test", model="chat", url="https://gateway.invalid/v1")
        self.enterContext(patch.object(socket, "getaddrinfo", return_value=[
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.1.2.3", 443))]))
        self.send = self.enterContext(patch.object(httpx.HTTPTransport, "handle_request"))
        self.output = []

    def stream(self, callback=None):
        return provider.post_chat(self.config.chat_url(), "placeholder", {"stream": True},
                                  on_delta=callback or self.output.append)

    def test_content_arrives_before_next_frame_and_tools_are_assembled_only_at_end(self):
        def chunks():
            yield frame({"choices": [{"index": 1, "delta": {"content": "other"}},
                                     {"index": 0, "delta": {"reasoning_content": "hidden"}}]})
            self.assertEqual(self.output, [])
            for byte in token("核查", reasoning="hidden"):
                yield bytes([byte])
            self.assertEqual(self.output, ["核查"])
            yield token("中", tool_calls=[{"index": 0, "id": "call-1", "type": "function",
                                          "function": {"name": "read", "arguments": '{"id":'}}])
            self.assertEqual(self.output, ["核查", "中"])
            yield token(None, "tool_calls", tool_calls=[{"index": 0, "function": {"arguments": '"private"}'}}])
            yield frame({"choices": [], "usage": {"total_tokens": 8}, "model": "served"})
            yield b"data: [DONE]\n\n"
            self.fail("read past completion")

        self.send.return_value = httpx.Response(200, content=chunks())
        result = self.stream()
        self.assertEqual(self.output, ["核查", "中"])
        self.assertEqual(result["usage"], {"total_tokens": 8})
        self.assertEqual(result["model"], "served")
        choice = result["choices"][0]
        self.assertEqual(choice["finish_reason"], "tool_calls")
        self.assertEqual(choice["message"]["content"], "核查中")
        self.assertEqual(choice["message"]["tool_calls"][0]["function"],
                         {"name": "read", "arguments": '{"id":"private"}'})

    def test_callback_failure_midstream_is_unknown_and_not_retried(self):
        def fail(text):
            raise RuntimeError("private error")

        self.send.return_value = httpx.Response(200, content=token("first") + token("last", "stop"))
        with self.assertRaises(provider.ModelError) as error:
            self.stream(fail)
        self.assertTrue(error.exception.unknown)
        self.assertNotIn("private", str(error.exception))
        self.send.assert_called_once()

    def test_only_explicit_preflight_rejection_allows_one_fallback(self):
        data = {"choices": [{"message": {"role": "assistant", "content": "done"}}]}
        for status, code in ((400, "unsupported_parameter"), (422, "unsupported_value")):
            with self.subTest(code=code):
                self.send.reset_mock()
                rejection = {"error": {"param": "stream", "code": code}}
                self.send.side_effect = [httpx.Response(status, json=rejection), httpx.Response(200, json=data)]
                self.assertEqual(self.stream(), data)
                first, second = [call.args[0] for call in self.send.call_args_list]
                self.assertIn("text/event-stream", first.headers["accept"])
                self.assertTrue(json.loads(first.content)["stream"])
                self.assertEqual(second.headers["accept"], "application/json")
                if code == "unsupported_parameter":
                    self.assertNotIn("stream", json.loads(second.content))
                else:
                    self.assertIs(json.loads(second.content)["stream"], False)
                self.assertEqual(self.output, [])
                self.send.reset_mock()
                self.send.side_effect = [httpx.Response(status, json=rejection) for _ in range(2)]
                with self.assertRaises(provider.ModelError):
                    self.stream()
                self.assertEqual(self.send.call_count, 2)

    def test_never_downgrade_on_other_errors_or_ambiguous_output(self):
        rejection = {"error": {"param": "stream", "code": "unsupported_parameter"}}
        for fault, unknown in (
            (httpx.Response(400, text="unsupported stream parameter"), False),
            (httpx.Response(422, json=rejection | {"usage": {"total_tokens": 8}}), False),
            (httpx.Response(400, json={"error": {"param": "tools", "code": "unsupported_parameter"}}), False),
            (httpx.Response(200, content=frame(rejection)), True),
            (httpx.Response(200, content=token("partial")), True),
            (httpx.ReadTimeout("private"), True),
        ):
            with self.subTest(fault=fault):
                self.send.reset_mock()
                self.send.side_effect = [fault]
                with self.assertRaises(provider.ModelError) as error:
                    self.stream()
                self.assertIs(error.exception.unknown, unknown)
                self.send.assert_called_once()

    def test_live_roles_filter_split_secrets_and_reasoning_without_replaying_deltas(self):
        self.enterContext(patch.object(node_output, "monotonic", side_effect=count(1)))
        for role in ("controller", "analyst"):
            with self.subTest(role=role):
                self.send.reset_mock()
                settle = Mock(replay=None)
                events = []
                recorder = node_output.Recorder("root", lambda **event: events.append(event))
                recorder.protect("placeholder")

                @contextmanager
                def meter(name, body):
                    self.assertEqual(name, role)
                    self.assertFalse(body["stream"])  # stable pre-streaming ledger fingerprint
                    yield settle

                wire = (token("核查<th") + token("ink>hidden") + token("</think>place")
                        + token("holder中", "stop") + frame({
                            "choices": [], "usage": {"total_tokens": 8}, "model": "served"}))
                self.send.return_value = httpx.Response(200, content=wire)
                with recorder.bind(), node_output.activity(role, "核查"):
                    for _ in range(2):
                        with node_output.message():
                            answer = agent_model._complete(self.config, "placeholder", {"messages": []}, role, meter)
                        self.assertEqual(answer.content, "核查<think>hidden</think>placeholder中")
                        settle.replay = settle.response
                self.assertTrue(json.loads(self.send.call_args.args[0].content)["stream"])
                self.send.assert_called_once()
                settle.assert_called_once_with({"total_tokens": 8}, "served")
                deltas = [e for e in events if e["kind"] == "output.delta"]
                self.assertEqual("".join(e["text"] for e in deltas), "核查[已隐藏]中")
                self.assertEqual({e["role"] for e in deltas}, {role})

    def test_plain_message_never_publishes_generator_structured_calls_or_probes(self):
        events = []
        recorder = node_output.Recorder("root", lambda **event: events.append(event))
        with recorder.bind(), node_output.message():
            structured = {"response_format": {"type": "json_object"}}
            for role, extra in ((None, {}), ("generator", {}), ("controller", structured)):
                self.send.return_value = httpx.Response(200, content=token('{"ok":true}', "stop"))
                agent_model._complete(self.config, "placeholder", {"messages": [], **extra}, role)
                self.assertFalse(json.loads(self.send.call_args.args[0].content)["stream"])
        self.assertEqual(events, [])

    def test_generator_streams_progress_only_in_an_explicit_structured_context(self):
        events = []
        recorder = node_output.Recorder("root", lambda **event: events.append(event))

        def chunks():
            yield token('{"items":["private-draft"')
            self.assertTrue(any(e["kind"] == "progress" for e in events))
            yield token(']}', "stop")

        self.send.return_value = httpx.Response(200, content=chunks())
        body = {"messages": [], "response_format": {"type": "json_object"}}
        with recorder.bind(), node_output.activity("generator", "设计用例"), node_output.structured():
            answer = agent_model._complete(self.config, "placeholder", body, "generator")
        self.assertTrue(json.loads(self.send.call_args.args[0].content)["stream"])
        self.assertEqual(json.loads(answer.content), {"items": ["private-draft"]})
        self.assertNotIn("private-draft", str(events))
        self.assertEqual([e["text"] for e in events if e["kind"] == "progress"], ["正在生成结果"])
        self.assertFalse(any(e["kind"].startswith("output.") for e in events))
