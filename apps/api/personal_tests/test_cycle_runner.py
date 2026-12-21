"""Functional execution uses a disposable loopback application, never a live customer system."""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
import socket
from threading import Thread
import time
import unittest
from unittest.mock import patch

from pydantic import ValidationError

from apps.api.app.personal import cycle_runner as runner
from apps.api.app.personal.storage import Conflict


class ArticleHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        payload = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.server.calls.append((self.command, self.path, payload, self.headers))
        path = self.path.split("?", 1)[0]
        if path == "/drop":
            return
        if path == "/trickle":
            self.send_response(200)
            self.end_headers()
            try:
                for _ in range(150):
                    self.wfile.write(b"x")
                    time.sleep(0.02)
            except OSError:
                pass  # Client stopped reading at its absolute deadline.
            return
        code, content, media = 200, self.server.data, "application/json"
        if path.startswith("/status/"):
            code = int(path.rsplit("/", 1)[1])
        if path == "/articles" and self.command != "GET":
            self.server.data["title"] = json.loads(payload)["title"]
            code = 201
        if path == "/empty":
            content = b""
        if path == "/invalid":
            content = b'{"unfinished":'
        if path == "/ambiguous":
            content = b'{"title":"A","title":"B"}'
        if path == "/html":
            media, content = "text/html", b"<html>Sign in</html>"
        if path == "/large":
            content = b"z" * (runner.MAX_RESPONSE + 1)
        if code == 204:
            content = b""
        self.send_response(code)
        if code == 302:
            self.send_header("Location", "/articles")
        self.send_header("Content-Type", media)
        self.end_headers()
        self.wfile.write(content if isinstance(content, bytes) else json.dumps(content).encode())

    do_POST = do_PUT = do_PATCH = do_DELETE = do_GET


def step(path="/articles", **kwargs):
    return {"method": "GET", "path": path, "status": 200} | kwargs


class RunnerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), ArticleHandler)
        cls.addClassCleanup(cls.server.server_close)
        Thread(target=cls.server.serve_forever, args=(0.03,), daemon=True).start()
        cls.addClassCleanup(cls.server.shutdown)
        cls.origin = "http://127.0.0.1:" + str(cls.server.server_port)

    def setUp(self):
        self.server.calls = []
        self.server.data = {"title": "private-actual-text", "meta": {"build": "b104"},
                            "items": [{"id": 2, "ready": True, "extra": [False, None, 3]}]}
        self.events = []

    def execute(self, *steps, progress=None):
        result = runner.execute(self.origin, dict(case_id="article", steps=steps), progress or self.events.append)
        if progress is None:
            self.assertEqual(result["steps"], self.events)
            self.events.clear()
        self.assertEqual(result["case_id"], "article")
        return result

    def test_environment_and_relative_paths(self):
        self.assertEqual(runner.validate_origin(self.origin + "/"), self.origin)
        self.assertEqual(runner.validate_origin("HTTPS://Test.Example.org:9443/"), "https://test.example.org:9443")
        self.assertEqual(runner.validate_origin("http://10.1.2.3"), "http://10.1.2.3")
        for value in ("http://127.0.0.1", "http://localhost:1234", "http://[::1]:8000",
                      "http://127.0.0.2:80", "http://169.254.10.10", "http://0.0.0.0", "http://224.0.0.1",
                      "https://test.example.org:0", "ftp://example.org", "https://name:test@example.org",
                      "http://example.org/version", "https://example.org?", "https://example.org/#x"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                runner.validate_origin(value)
        self.assertEqual(runner.validate_path("/tasks/task-123456"), "/tasks/task-123456")
        self.assertEqual(runner.validate_path("/a/b?q=标题%20A&count=5"), "/a/b?q=标题%20A&count=5")
        for path in ("a", "//other.example/path", "/a\\b", "/a#b", "/a/../b", "/a\rb",
                     "/a?password=test", "/a?api%5Fkey=test", "/a?token=test"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                runner.validate_path(path)

    def test_strict_plan_before_any_request(self):
        for bad in (step(method="TRACE"), step(field="meta.build"), step(status=True), step(status=503),
                    step(body={"title": "test"}), step(expected=False),
                    step(method="POST", body={"nested": [{"apiKey": "test"}]}),
                    step(field="a..b", expected=3), step(field="title", expected=float("inf")),
                    step(field="title", expected="a" * runner.MAX_INPUT), step(extra="not allowed")):
            with self.subTest(bad=list(bad)), self.assertRaises(ValidationError):
                runner.Step.model_validate(bad)
        with self.assertRaises(Conflict):
            self.execute(step(method="POST", body={"title": "first"}), step("missing-leading-slash"))
        self.assertFalse(self.server.calls)

    def test_authorized_write_then_read_and_live_progress_without_payloads(self):
        def progress(evidence):
            self.assertEqual(evidence["index"], len(self.server.calls))
            self.events.append(evidence)

        create = step(method="POST", body={"title": "标题", "note": "private-request"}, status=201)
        read = step("/articles?q=private-query", field="title", expected="标题")
        with patch.dict(os.environ, {"HTTP_PROXY": "http://127.0.0.1:1", "NO_PROXY": ""}):
            result = self.execute(create, read, progress=progress)
        self.assertEqual(result["status"], "passed")
        self.assertEqual(result["steps"], self.events)
        self.assertEqual(result["steps"][1]["path"], "/articles")
        self.assertEqual([r[0] for r in self.server.calls], ["POST", "GET"])
        self.assertEqual(json.loads(self.server.calls[0][2]), create["body"])
        self.assertEqual(self.server.calls[1][1], read["path"])
        self.assertEqual(self.server.calls[0][3]["Host"], self.origin.split("//")[1])
        self.assertNotIn("private-", str(result))

    def test_strict_nested_assertion_and_object_order(self):
        def check(value, key="items.0"):
            return self.execute(step(field=key, expected=value))["status"]

        self.assertEqual(check({"ready": True, "id": 2, "extra": [False, None, 3]}), "passed")
        self.assertEqual(check({"ready": 1, "id": 2, "extra": [False, None, 3]}), "failed")
        self.assertEqual(check([0, None, 3], "items.0.extra"), "failed")
        self.assertEqual(check(None, "items.0.extra.1"), "passed")
        self.assertEqual(check(None, "items.1"), "failed")
        self.assertEqual(check(2.0, "items.0.id"), "failed")

    def test_mismatch_and_pause_stop_before_later_writes(self):
        write = step(method="PUT", body={"title": "next"}, status=201)
        result = self.execute(step(), step(field="title", expected="expected"), write)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["steps"][-1]["index"], 2)
        self.assertNotIn("private-actual-text", str(result))
        self.assertEqual(len(self.server.calls), 2)

        def pause(_):
            raise InterruptedError

        with self.assertRaises(InterruptedError):
            self.execute(step(), write, progress=pause)
        self.assertEqual(len(self.server.calls), 3)
        self.assertEqual(self.execute(step("/status/422", status=422))["status"], "passed")
        self.assertEqual(self.execute(step("/status/404"))["status"], "failed")
        self.assertEqual(self.execute(step("/status/204", status=204))["status"], "passed")

    def test_indeterminate_requests_never_resend_or_follow_redirects(self):
        for path in ("/invalid", "/ambiguous", "/empty", "/html", "/large", "/drop", "/status/302",
                     "/status/401", "/status/403", "/status/408", "/status/429", "/status/502", "/status/503"):
            with self.subTest(path=path):
                before = len(self.server.calls)
                result = self.execute(step(path, method="POST", body={"title": "test"}), step())
                self.assertEqual(result["status"], "unverified", result)
                self.assertEqual(len(self.server.calls), before + 1)
                self.assertNotIn("private-actual-text", str(result))

    def test_bounded_trickle_and_dns_cannot_target_local_by_alias(self):
        start = time.monotonic()
        # Include client startup on Windows. The server writes every 20ms for
        # 3s, so the absolute deadline must still interrupt an active stream.
        with patch.object(runner, "STEP_SECONDS", 1.0):
            result = self.execute(step("/trickle"))
        self.assertLess(time.monotonic() - start, 2)
        self.assertEqual(result["status"], "unverified")
        self.assertIn("超时", result["steps"][0]["actual"])
        self.assertEqual([call[1] for call in self.server.calls], ["/trickle"])
        with patch.object(socket, "getaddrinfo", return_value=[
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", self.server.server_address)]):
            with self.assertRaises(Conflict):
                runner.read_build("http://qa.invalid:" + str(self.server.server_port), "/version", "meta.build")
        self.assertEqual(len(self.server.calls), 1)

    def test_read_build_requires_a_real_scalar_and_available_environment(self):
        def read():
            return runner.read_build(self.origin, "/version", "meta.build")
        self.assertEqual(read(), "b104")
        self.server.data["meta"]["build"] = 105
        self.assertEqual(read(), "105")
        for value in (None, True, "", ["a"], {"part": 2}, "private\ntext"):
            self.server.data["meta"]["build"] = value
            with self.subTest(value=value), self.assertRaises(Conflict):
                read()
        for path in ("/invalid", "/status/401", "/status/404"):
            with self.assertRaises(Conflict):
                runner.read_build(self.origin, path, "meta.build")
