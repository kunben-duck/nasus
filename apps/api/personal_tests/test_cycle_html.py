"""Anonymous HTML checks use a disposable HTTP fixture and never a user session."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from threading import Thread
import time
import unittest
from unittest.mock import Mock, patch

from pydantic import ValidationError

from apps.api.app.personal import cycle_runner as runner
from apps.api.app.personal.storage import Conflict


HTML = dict(method="GET", path="/?lang=zh", status=200, html=True)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.server.calls.append((self.command, self.path, self.headers))
        if self.path == "/drop":
            return
        status, media, body = self.server.response
        self.send_response(status)
        if media is not None:
            self.send_header("Content-Type", media)
        if self.path == "/duplicate":
            self.send_header("Content-Type", "text/html")
        if 300 <= status < 400:
            self.send_header("Location", "/must-not-follow")
        if self.path == "/compressed":
            self.send_header("Content-Encoding", "gzip")
        if self.path == "/truncated":
            self.send_header("Content-Length", str(len(body) + 1))
        self.end_headers()
        try:
            if self.path == "/trickle":
                self.wfile.write(b"<html>")
                for _ in range(100):
                    self.wfile.write(b" ")
                    time.sleep(0.02)
            elif self.path == "/split":
                for part in (body, b"<hT", b"Ml>"):
                    self.wfile.write(part)
                    time.sleep(0.01)
            else:
                self.wfile.write(body)
        except OSError:
            pass  # Early rejection or an expired deadline.


class HtmlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = cls.enterClassContext(ThreadingHTTPServer(("127.0.0.1", 0), Handler))
        Thread(target=cls.server.serve_forever, args=(0.02,), daemon=True).start()
        cls.addClassCleanup(cls.server.shutdown)
        cls.origin = f"http://127.0.0.1:{cls.server.server_port}"

    def setUp(self):
        self.server.calls = []

    def observe(self, outcome, *, code=200, media="text/html", body=b"<html>", **overrides):
        self.server.response = code, media, body
        events = []
        before = len(self.server.calls)
        step = runner.Step(**(HTML | overrides))
        result = runner.execute(self.origin, dict(case_id="home", steps=[step]), events.append)
        self.assertEqual(len(self.server.calls), before + 1)
        self.assertEqual(result["status"], outcome, result)
        self.assertEqual(result["steps"], events)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["status"], outcome)
        if step.html:
            self.assertIn("text/html", events[0]["expected"])
            self.assertIn("<html", events[0]["expected"])
            self.assertIn("HTTP ", events[0]["actual"])
            self.assertIn("Content-Type", events[0]["actual"])
            if step.path != "/drop":
                self.assertIn(f"HTTP {code}", events[0]["actual"])
        return events[0]["actual"]

    def test_opt_in_is_strict_and_legacy_snapshots_are_stable(self):
        old = dict(method="GET", path="/", body=None, status=200, field="", expected=None)
        self.assertEqual(runner.Step(**old).model_dump(), old)
        self.assertEqual(runner.Step(**old, html=False).model_dump(), old)
        self.assertEqual(runner.Step(**old, html=True).model_dump(), old | {"html": True})
        for change in (dict(html=1), dict(html="true"), dict(method="POST"), dict(method="DELETE"),
                       dict(status=201), dict(body={}), dict(field="title", expected=None), dict(expected=False)):
            with self.subTest(change=change), self.assertRaises(ValidationError):
                runner.Step(**(HTML | change))
        self.observe("unverified", html=False)
        self.assertEqual(self.server.calls[0][2]["Accept"], "application/json")
        self.observe("passed", html=False, field="ok", expected=True, media="application/json", body=b'{"ok":true}')

    def test_logged_in_fetch_rejected_before_any_request(self):
        fetch = Mock()
        first = dict(method="GET", path="/ordinary", status=200)
        for writes in (False, True):
            with self.assertRaisesRegex(Conflict, "登录"):
                runner.execute(self.origin, dict(case_id="home", steps=[first, HTML]),
                               self.fail, fetch=fetch, allow_writes=writes)
        fetch.assert_not_called()
        self.assertFalse(self.server.calls)

    def test_direct_get_one_request_exact_media_and_sanitized_opening(self):
        body = ('<!DOCTYPE html>\r\n<HTML lang="zh" data-token="private-session"><head>'
                '<script>private-script()</script><body>private-data@example.com</body></html>')
        with patch.dict(os.environ, {"HTTP_PROXY": "http://127.0.0.1:1", "NO_PROXY": ""}):
            actual = self.observe("passed", media='TeXT/HtMl; mode="private-detail"; CHARSET="Gb18030"',
                                  body=body.replace("zh", "中文").encode("gb18030"))
        self.assertEqual(self.server.calls[0][:2], ("GET", "/?lang=zh"))
        headers = self.server.calls[0][2]
        self.assertEqual(headers["Accept"], "text/html")
        self.assertEqual(headers["Accept-Encoding"], "identity")
        for name in ("Authorization", "Cookie", "Content-Type", "Content-Length"):
            self.assertNotIn(name, headers)
        self.assertIn("text/html", actual)
        self.assertIn("Gb18030", actual)
        opening = actual.split("开头片段 ")[1]
        self.assertIn("＜html＞", opening)
        self.assertLessEqual(len(opening), 200)
        for forbidden in ("private", "script", "token", "中文", "\n", "\r", "@"):
            self.assertNotIn(forbidden, actual)

    def test_full_stream_including_tail_and_chunk_boundary(self):
        self.observe("passed", path="/split", body=b"." * (runner.MAX_RESPONSE + 1))
        self.observe("passed", media="text/html; charset=UTF-16", body="首页<Html lang".encode("utf-16"))
        self.observe("failed", body=b"<!doctype html><body>No root</body>")
        self.observe("failed", body=b"")
        for body in (b"<html>\xff", b"<html>" + b"x" * runner.MAX_RESPONSE + b"\xe5\xaf"):
            actual = self.observe("failed", body=body)
            self.assertIn("UTF-8", actual)
            self.assertIn("UnicodeDecodeError", actual)
            self.assertNotIn("\\x", actual)

    def test_invalid_charset_no_fallback_or_unsafe_diagnostics(self):
        for charset, reason in (("unknown-charset", "LookupError"), ("ascii", "UnicodeDecodeError"),
                                ("utf-8; charset=gbk", "ValueError"), ("", "ValueError"),
                                ("unicode_escape", "LookupError"), ('"private@example.com"', "ValueError")):
            with self.subTest(charset=charset):
                actual = self.observe("failed", media="text/html; charset=" + charset,
                                      body="<html>private-正文".encode())
                self.assertIn(reason, actual)
                self.assertNotIn("private", actual)

    def test_no_redirect_no_retry_no_partial_success(self):
        for code in (201, 204, 301, 302, 307, 308, 403, 404, 429, 503):
            with self.subTest(code=code):
                self.observe("failed", code=code)
        for media in (None, "text/html-extra", "application/xhtml+xml", "text/plain; flag=text/html"):
            with self.subTest(media=media):
                self.assertIn("＜html＞", self.observe("failed", media=media))
        self.observe("failed", path="/duplicate")
        for path in ("/drop", "/truncated", "/compressed"):
            with self.subTest(path=path):
                self.observe("unverified", path=path)

    def test_absolute_deadline_even_when_valid_html_arrives_first(self):
        self.assertEqual(runner.HTML_SECONDS, 5)
        self.assertEqual(runner.STEP_SECONDS, 15)
        start = time.monotonic()
        with patch.object(runner, "HTML_SECONDS", 0.2):
            self.assertIn("超时", self.observe("unverified", path="/trickle"))
        self.assertLess(time.monotonic() - start, 1.5)
