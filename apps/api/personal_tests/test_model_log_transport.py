"""Exercise the actual model adapter, including rejected attempts and live streams."""
from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch

import httpx

from apps.api.app.personal import model_logs, provider
from apps.api.app.personal.storage import Workspace

URL = httpx.URL("http://127.0.0.1:60091/v1/chat/completions")
SECRET = "private-auth-value"
BODY = {"model": "requested", "messages": [{"role": "user", "content": "hello"}], "stream": False}
USAGE = {"prompt_tokens": 3, "completion_tokens": 4, "total_tokens": 7}
REPLY = {"model": "served", "choices": [{"message": {"role": "assistant", "content": "answer"},
                                         "finish_reason": "stop"}], "usage": USAGE}


def event(data):
    return ("data: " + json.dumps(data, ensure_ascii=False) + "\r\n\r\n").encode()


class TransportLogs(unittest.TestCase):
    def setUp(self):
        self.ws = Workspace(Path(self.enterContext(TemporaryDirectory())))
        self.logs = self.ws.model_logs
        self.logs.configure(detailed=True, retention_days=7)
        self.transport = patch.object(httpx.HTTPTransport, "handle_request")
        self.send = self.transport.start()
        self.addCleanup(self.transport.stop)

    def call(self, *, body=BODY, url=URL, on_delta=None):
        with model_logs.bind(self.ws, source="connect"):
            return provider.post_chat(url, SECRET, body, on_delta=on_delta)

    def latest(self):
        return self.logs.detail(self.logs.list()["items"][0]["id"])

    def test_tcp_timing_comes_from_real_loopback_connection(self):
        self.transport.stop()

        class Local(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(REPLY).encode())

        server = self.enterContext(HTTPServer(("127.0.0.1", 0), Local))
        worker = Thread(target=server.serve_forever, args=(0.03,), daemon=True)
        worker.start()
        self.addCleanup(worker.join, 2)
        self.addCleanup(server.shutdown)
        self.assertEqual(self.call(url=URL.copy_with(port=server.server_port)), REPLY)
        row = self.latest()
        self.assertGreaterEqual(row["connect_ms"], 0)
        self.assertLessEqual(row["connect_ms"], row["elapsed_ms"])
        self.assertNotIn(SECRET.encode(), self.logs.path.read_bytes())

    def test_json_detail_and_summary_only(self):
        self.send.return_value = httpx.Response(200, json=REPLY, headers={"X-Request-ID": "request-1"})
        self.assertEqual(self.call(), REPLY)
        row = self.latest()
        self.assertEqual((row["status"], row["http_status"], row["request_id"]), ("success", 200, "request-1"))
        self.assertEqual((row["model"], row["served_model"], row["finish_reason"]), ("requested", "served", "stop"))
        self.assertEqual(row["usage"], USAGE)
        self.assertEqual((row["request"], row["response"], row["frames"]), (BODY, REPLY, []))
        self.assertIsNone(row["first_token_ms"])
        self.assertGreaterEqual(row["elapsed_ms"], 0)
        self.logs.configure(detailed=False, retention_days=7)
        self.call()
        row = self.latest()
        self.assertEqual(row["usage"], USAGE)
        self.assertEqual((row["request"], row["response"], row["frames"]), (None, None, []))
        self.assertNotIn(SECRET.encode(), self.logs.path.read_bytes())

    def test_mislabeled_sse_live_then_done_and_usage_without_leaking_split_secret(self):
        text = []

        def chunks():
            yield b": ping\r\n\r\n"
            yield event({"choices": [{"delta": {"role": "assistant", "reasoning_content": "private-reason"}}]})
            self.assertIsNone(self.latest()["first_token_ms"])
            for byte in event({"choices": [{"delta": {"content": "你好" + SECRET[:7]}}]}):
                yield bytes([byte])
            live = self.latest()
            self.assertEqual(live["status"], "running")
            self.assertIsNotNone(live["first_token_ms"])
            self.assertNotIn(SECRET[:7], str(live))
            self.assertEqual(text, ["你好" + SECRET[:7]])
            yield event({"choices": [{"delta": {"content": SECRET[7:]}, "finish_reason": "stop"}]})
            yield event({"model": "served", "choices": [], "usage": USAGE})
            yield b"data: [DONE]\n\n"
            self.fail("Logger read past [DONE]")

        self.send.return_value = httpx.Response(200, content=chunks(), headers={"Content-Type": "application/json"})
        result = self.call(on_delta=text.append)
        self.assertEqual(result["choices"][0]["message"]["content"], "你好" + SECRET)
        row = self.latest()
        self.assertEqual(row["usage"], USAGE)
        self.assertEqual(row["served_model"], "served")
        self.assertEqual(row["finish_reason"], "stop")
        self.assertEqual(row["frames"][-1]["data"], "[DONE]")
        self.assertEqual(len(row["frames"]), 5)
        self.assertLessEqual(row["first_token_ms"], row["elapsed_ms"])
        self.assertIn("你好", str(row["response"]))
        for value in (SECRET[:7], SECRET[7:], "private-reason"):
            self.assertNotIn(value, str(row))
            self.assertNotIn(value.encode(), self.logs.path.read_bytes())

    def test_each_explicit_fallback_is_a_separate_attempt_within_one_trace(self):
        rejection = {"error": {"param": "stream", "code": "unsupported_parameter"}}
        self.send.side_effect = [httpx.ConnectError(SECRET), httpx.Response(400, json=rejection),
                                 httpx.Response(200, json=REPLY)]
        self.assertEqual(self.call(body=BODY | {"stream": True}, url=URL.copy_with(host="localhost")), REPLY)
        self.assertEqual(self.send.call_count, 3)
        rows = list(reversed(self.logs.list()["items"]))
        self.assertEqual([r["status"] for r in rows], ["error", "error", "success"])
        self.assertEqual(len({r["trace_id"] for r in rows}), 1)
        self.assertEqual(len({r["id"] for r in rows}), 3)
        self.assertEqual([r["attempt"] for r in rows], [1, 2, 3])
        self.assertEqual(self.logs.detail(rows[1]["id"])["response"], rejection)
        self.assertNotIn("stream", self.logs.detail(rows[2]["id"])["request"])
        self.assertNotIn(SECRET, str(rows))

    def test_interrupted_stream_keeps_received_frames_and_never_replays(self):
        def chunks():
            yield event({"choices": [{"delta": {"content": "first"}}]})
            raise httpx.ReadTimeout(SECRET)

        self.send.return_value = httpx.Response(200, content=chunks(), headers={"Request-ID": "timeout-1"})
        with self.assertRaises(provider.ModelError) as raised:
            self.call(body=BODY | {"stream": True})
        self.assertTrue(raised.exception.unknown)
        row = self.latest()
        self.assertEqual((row["status"], row["http_status"], row["request_id"]), ("unknown", 200, "timeout-1"))
        self.assertEqual(row["error_code"], "read_timeout")
        self.assertIn("first", str(row["frames"]))
        self.assertNotIn(SECRET, str(row))
        self.send.assert_called_once()

    def test_failed_http_call_never_reads_an_open_ended_body_for_diagnostics(self):
        def blocked():
            self.fail("Logger waited for error stream")
            yield b""

        self.send.return_value = httpx.Response(502, content=blocked())
        with self.assertRaises(provider.ModelError):
            self.call()
        self.assertEqual((self.latest()["status"], self.latest()["http_status"]), ("error", 502))
        self.send.return_value = httpx.Response(401, json={"error": {"message": "denied", "api_key": SECRET}})
        with self.assertRaises(provider.ModelError):
            self.call()
        row = self.latest()
        self.assertIn("denied", str(row["response"]))
        self.assertNotIn(SECRET, str(row))
        self.assertEqual(row["http_status"], 401)

    def test_dns_failure_and_invalid_sse_have_diagnostic_rows(self):
        with patch("socket.getaddrinfo", side_effect=OSError(SECRET)), self.assertRaises(provider.ModelError):
            self.call(url=URL.copy_with(host="gateway.invalid"))
        self.send.assert_not_called()
        self.assertEqual(self.latest()["error_code"], "dns")
        self.send.return_value = httpx.Response(200, text=f"data: {{{SECRET}\n\n")
        with self.assertRaises(provider.ModelError):
            self.call()
        row = self.latest()
        self.assertEqual(row["status"], "unknown")
        self.assertIn("JSON", str(row["frames"]))
        self.assertNotIn(SECRET, str(row))
