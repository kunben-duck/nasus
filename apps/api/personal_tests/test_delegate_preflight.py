"""P14. A design pass can observe labels, but must not execute a case or collect results."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from threading import Thread
from time import monotonic, sleep
import unittest
from unittest.mock import Mock, patch

from apps.api.app.personal import cycle_login, cycle_runner, cycle_store, delegate_preflight as preflight
from apps.api.personal_tests import test_delegate_flow


class _Fixture(unittest.TestCase):
    def setUp(self):
        self.f = f = test_delegate_flow.DelegationTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.addCleanup(f.service.logins.close)
        self.node = Mock()

    def start(self, **options):
        self.f.start(**options)
        with self.f.ws.transaction() as db:
            self.cycle = cycle_store.get(db, self.f.pid, self.f.id)


class PreflightTests(_Fixture):
    def inspect(self, **changes):
        return preflight.inspect(self.f.service, self.cycle | changes, ["在城市查询配送，核对帮助中心。"], self.node)

    def test_check_grants_version_entry_and_login_before_browser(self):
        self.start(allow_writes=True)
        with patch.object(preflight, "_anonymous") as launch:
            for changes in (dict(authorized=False), dict(browser_authorized=False), dict(_skills={}),
                            dict(_skills={"ui-automation": "old"}), dict(entry_path="/?code=private"),
                            dict(stale_reason="已过期"), dict(login_required=True, _login_id="expired")):
                self.assertEqual(self.inspect(**changes), [])
            self.f.service.stop.set()
            self.assertEqual(self.inspect(), [])
            launch.assert_not_called()
        self.assertNotIn("private", str(self.node.mock_calls))

    def test_wrong_build_skips_navigation(self):
        self.start(build="v1", build_path="/build")
        with patch.object(cycle_runner, "read_build", return_value="v2") as check, \
                patch.object(preflight, "_anonymous") as launch:
            self.assertEqual(self.inspect(), [])
            check.assert_called_once()
            launch.assert_not_called()

    def test_match_only_unambiguous_control_names_in_scope(self):
        labels = [("城市", "textbox"), ("确定", "button"), ("确定", "tab"), ("查询", "output"),
                  ("密码", "textbox"), ("删除全部", "button"), ("https://site.invalid/", "link")]
        result = preflight._match(labels, ["确定城市查询密码 https://site.invalid/"])
        self.assertEqual(result, [dict(name="城市", role="textbox")])

    def test_browser_failure_exposes_no_exception_text(self):
        self.start()
        with patch.object(preflight, "_anonymous", side_effect=OSError("private")):
            self.assertEqual(self.inspect(), [])
        self.assertNotIn("private", str(self.node.mock_calls))


class Site(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        self.server.calls.append("POST")
        self.send_error(405)

    def do_GET(self):
        self.server.calls.append(self.path)
        content = {
            "/welcome": "<h1>首页</h1>",
            "/catalog": """<label for="city">城市</label><input id="city" value="机密数据">
                <button onclick="fetch('/clicked')">查询</button><span>禁止回传</span>
                <input type=file aria-label="配送"><textarea>配送</textarea><button hidden>配送</button>
                <button data-nasus-mask>核对</button><a href="https://example.invalid">配送</a>
                <button>无关操作</button>
                <script>setTimeout(() => document.body.insertAdjacentHTML('beforeend',
                  '<a href="/docs">帮助中心</a>'), 160)</script>""",
            "/write": """<button>查询</button><script>fetch('/write', {method:'POST'})</script>""",
            "/jump": """<button>查询</button><script>location.href='/other'</script>""",
            "/expired": """<input type="password"><button>查询</button>""",
        }.get(self.path, "")
        data = ('<!doctype html><meta charset="utf-8"><link rel="icon" href="data:,">' + content).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@unittest.skipUnless(os.environ.get("NASUS_PERSONAL_CHROMIUM"), "Requires real local Chromium")
class BrowserTests(_Fixture):
    def setUp(self):
        self.server = server = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), Site))
        server.calls = []
        Thread(target=server.serve_forever, args=(.02,), daemon=True).start()
        self.addCleanup(server.shutdown)
        self.origin = f"http://127.0.0.1:{server.server_port}"
        super().setUp()
        self.expected = [dict(name="城市", role="textbox"), dict(name="查询", role="button"),
                         dict(name="帮助中心", role="link")]

    def check(self, path, expected, login_id=""):
        self.start(url=self.origin + path, allow_writes=True, login_id=login_id)
        hints = preflight.inspect(self.f.service, self.cycle, ["在城市查询配送，核对帮助中心。"], self.node)
        self.assertEqual(hints, expected, self.node.mock_calls)
        for private in (self.origin, "机密数据", "禁止回传", "无关操作", "/docs"):
            self.assertNotIn(private, str(self.node.mock_calls))
        self.f.visit.assert_not_called()

    def test_only_agent_controls_are_read_while_native_requests_continue(self):
        self.check("/catalog", self.expected)
        self.check("/write", [self.expected[1]])
        self.check("/jump", [])
        self.assertEqual(self.server.calls, ["/catalog", "/write", "POST", "/jump", "/other"])

    def test_confirmed_tab_reuse_is_read_only_and_parked_after_each_pass(self):
        self.enterContext(patch.object(cycle_login, "_HEADLESS", True))
        manager = self.f.service.logins
        args = self.f.pid, self.origin + "/welcome"
        current = manager.command(args[0], "open", args[1])
        until = monotonic() + 20
        while current["state"] == "opening" and monotonic() < until:
            sleep(.05)
            current = manager.command(args[0], "status", args[1])
        self.assertEqual(current["state"], "pending", current)
        identifier = current["login_id"]
        manager.command(args[0], "confirm", args[1], identifier)
        self.check("/write", [self.expected[1]], identifier)
        self.check("/catalog", self.expected, identifier)
        manager.require(self.f.pid, self.origin, identifier)
        self.check("/expired", [], identifier)
        with self.assertRaises(cycle_login.LoginRequired):
            manager.require(self.f.pid, self.origin, identifier)
        self.assertEqual(self.server.calls, ["/welcome", "/write", "POST", "/catalog", "/expired"])
