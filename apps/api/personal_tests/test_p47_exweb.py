"""P47 Ex-Web checks using a confirmed, disposable Chromium window and no credentials."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from apps.api.app.personal import cycle_ui_runner
from apps.api.app.personal.storage import Conflict
from apps.api.personal_tests import (test_p19_dialogue as dialogue, test_p23_exweb as original,
                                     test_p31_exweb as recovery, test_p43_exweb as prior)

LAYOUTS = ("normal", "same401", "login-label", "cross401", "sso", "transient-form", "resume")
SIMPLE_QUERY = "你好，请用一句话介绍春天"
SIMPLE_BRIEF = f'新建一个会话，发送“{SIMPLE_QUERY}”，等待本次提问收到一条非空的助手回复。'
_ENTRY = original.PATH.partition("#")[0]
_FORM = """<form action="/login"><input type="password" aria-label="private-challenge">
           <button type="button" onclick="fetch('/unexpected')">登录</button></form>"""


class AuthenticatedChat(prior.GeneralizedChat):
    """Keep the chat, asset, session and answer services on distinct loopback origins."""

    def do_GET(self):
        ui = self.server.ui
        if self.path == "/dashboard":
            self.server.calls.append(("GET", self.path))
            return self.reply('<!doctype html><meta charset=utf-8><main>Ready</main>')
        if self.path == "/metrics":
            self.server.calls.append(("GET", self.path))
            self.send_response(401)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self.path == "/challenge-complete":
            ui.in_challenge = False
            return self.reply("ok")
        if self.path == "/sso":
            ui.in_challenge = True
            self.server.calls.append(("GET", self.path))
            # This is the identity provider's own navigation. No Nasus
            # operation, credential, callback token or browser reload is involved.
            return self.reply('<!doctype html><meta charset=utf-8>' + _FORM +
                              f'<script>setTimeout(()=>location.replace("{ui.origin + original.PATH}"),650)</script>')
        if self.path == _ENTRY and ui.layout == "sso" and not getattr(ui, "redirected", False):
            ui.redirected = True
            self.send_response(302)
            self.send_header("Location", ui.assets + "/sso")
            self.end_headers()
            return
        super().do_GET()

    def do_POST(self):
        if self.server.ui.layout == "simple" and self.path.startswith("/ask/"):
            self.server.calls.append(("POST", self.path))
            _, _, key, mode = self.path.split("/")
            if key not in self.server.chats or self.headers.get("X-Chat-Mode") != "qa":
                return self.send_error(400)
            payload = self.rfile.read(int(self.headers.get("Content-Length", 0))).decode()
            self.server.chats[key].append((mode, payload))
            return self.reply(getattr(self.server.ui, "simple_answer", "春风轻拂，万物复苏。") + "|")
        if self.path == "/write-status":
            self.server.calls.append(("POST", self.path))
            self.send_response(401)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        super().do_POST()

    def render(self, text, layout):
        ui = self.server.ui
        ui.in_challenge = False
        # Do not rely on page load counts. Read-only preflight may also open
        # the entry. Interrupt only after the server received the first query.
        if layout == "resume" and any(ui.chats.values()) and not getattr(ui, "restored", False):
            ui.in_challenge = True
            ui.calls.append(("challenge", "persistent"))
            return '<!doctype html><meta charset=utf-8>' + _FORM
        result = prior.GeneralizedChat.render(text, "intro")
        if layout == "simple":
            # No title node exists even after the server assigns a session ID.
            start = result.index('const h=document.createElement("h1")')
            result = result[:start] + result[result.index("if (!allocated)", start):]
        if layout == "same401":
            result += '<script>fetch("/metrics")</script>'
        if layout == "cross401":
            result += f'<script>fetch("{ui.assets}/metrics")</script>'
        if layout == "login-label":
            result += """<nav><button onclick="fetch('/unexpected')">登录</button></nav>"""
        if layout == "transient-form":
            ui.in_challenge = True
            ui.calls.append(("challenge", "transient"))
            result += (f'<div id="auth">{_FORM}</div>'
                       '<script>setTimeout(async()=>{await fetch("/challenge-complete");'
                       'document.getElementById("auth").remove()},650)</script>')
        if layout == "operation401":
            # Server received the message before this native operation failed.
            result = result.replace('const bubble=', 'await fetch("/write-status",{method:"POST"}); const bubble=')
        return result


class LoginRun:
    """Assert window continuity without exporting window handles or identifiers."""

    def __init__(self, site):
        self.site = site
        f = site.f
        self.manager = f.service.logins
        self.key = f.pid, site.ui.origin
        self.page = self.manager._windows[self.key].page
        self.original_id = self.status()["login_id"]
        self.before = f.read()["runs"][-1]["id"]
        site.assertEqual(self.status()["state"], "ready")
        self.checkpoint = {}

    def status(self):
        return self.manager.command(self.site.f.pid, "status", self.site.url)

    def same_window(self):
        return not self.page.is_closed() and self.manager._windows[self.key].page is self.page

    def resume(self):
        """Only on a synthetic site. Simulate the user's explicit login and confirmation."""
        site, f = self.site, self.site.f
        detail = f.read()
        site.assertEqual(detail["status"], "waiting_login")
        site.assertEqual(self.status()["state"], "pending")
        site.assertTrue(self.same_window())
        site.assertFalse(f.service.run_next())
        run, = detail["runs"]
        site.assertEqual(run["id"], self.before)
        site.assertIsNone(run["report"])
        first, = run["results"]
        site.assertEqual(first["status"], "passed")
        site.assertEqual(sum(map(len, site.chats.values())), 1)
        diagnostic = detail["login_diagnostic"]
        site.assertFalse(diagnostic["write_uncertain"])
        site.assertEqual(diagnostic["code"], "login_form")
        remaining, = [case for case in detail["cases"] if case["case_id"] != first["case_id"]]
        site.assertEqual(diagnostic["case_number"], remaining["number"])
        site.assertNotIn("private-challenge", str(detail))
        self.checkpoint = dict(status=detail["status"], window=self.status()["state"],
                               completed_cases=1, code=diagnostic["code"],
                               write_uncertain=diagnostic["write_uncertain"],
                               simulated_manual_confirmation=True)
        # No controller receives the login form. The user completes sign-in
        # in the original window, then explicitly confirms and resumes.
        async def user_returns():
            site.assertTrue(await self.page.locator('input[type=password]').is_visible())
            site.ui.restored = True
            # Use the local post-login landing page rather than navigating to
            # the same hash, which could leave the login document mounted.
            await self.page.goto(site.ui.origin + "/dashboard", wait_until="domcontentloaded")

        self.manager._submit(user_returns)
        renewed = self.manager.command(f.pid, "confirm", site.url, self.status()["login_id"])
        site.assertEqual(renewed["state"], "ready")
        site.assertNotEqual(renewed["login_id"], self.original_id)
        f.action("reauth", login_id=renewed["login_id"])
        site.assertTrue(f.service.run_next())
        completed = f.read()["runs"][-1]["results"]
        site.assertEqual([row for row in completed if row["case_id"] == first["case_id"]], [first])

    def summary(self):
        site = self.site
        return dict(window_state=self.status()["state"], same_window=self.same_window(),
                    same_run=site.f.read()["runs"][-1]["id"] == self.before, checkpoint=self.checkpoint,
                    same_origin_401=site.ui.calls.count(("GET", "/metrics")),
                    cross_origin_401=site.assets.calls.count(("GET", "/metrics")),
                    sso_visits=site.assets.calls.count(("GET", "/sso")),
                    transient_forms=site.ui.calls.count(("challenge", "transient")),
                    persistent_forms=site.ui.calls.count(("challenge", "persistent")))


def start_simple(site):
    # P23's local test site accepts its brief as a fixture constant.
    with patch.object(dialogue, "BRIEF", SIMPLE_BRIEF):
        site.start(login=True)


def verify_simple(site, detail, traces):
    case, = detail["cases"]
    site.assertEqual(case["environment"]["mode"], "fresh")
    site.assertEqual([step["action"] for step in case["steps"]], ["open", "send", "expect_reply"])
    site.assertFalse(case["steps"][-1].get("value"))
    site.assertEqual(recovery.observed(site), {"new-click": 1, "first-send": 1, "id-visible": 1})
    site.assertNotIn(("GET", "/events/unprepared"), site.ui.calls)
    trace, = traces
    selected = [r for r in trace if r["outcome"] == "selected"]
    site.assertEqual([r["action"] for r in selected], ["new", "confirm_fresh", "composer", "submit"])
    site.assertIn("bound_id", selected[1]["evidence"])
    site.assertNotIn("locate_title", [r["goal"] for r in trace])


def verify_flow(site, traces):
    detail = site.f.read()
    if site.ui.layout == "simple":
        verify_simple(site, detail, traces)
    else:
        prior.verify_flow(site, traces)
    site.assertTrue(detail["login_required"])
    state = site.auth_run.summary()
    site.assertEqual(state["window_state"], "ready")
    site.assertTrue(state["same_window"] and state["same_run"])
    site.assertEqual(site.ui.calls.count(("GET", "/welcome")), 1)
    for server in (site.ui, site.assets):
        site.assertNotIn(("GET", "/unexpected"), server.calls)
    for layout, signal in (("same401", "same_origin_401"), ("cross401", "cross_origin_401"),
                           ("sso", "sso_visits"), ("transient-form", "transient_forms"),
                           ("resume", "persistent_forms")):
        if site.ui.layout == layout:
            site.assertGreaterEqual(state[signal], 2 if layout in ("same401", "cross401", "transient-form") else 1)
        else:
            site.assertEqual(state[signal], 0)
    if site.ui.layout != "resume":
        site.assertEqual(site.auth_run.status()["login_id"], site.auth_run.original_id)
        site.assertFalse(state["checkpoint"])


@unittest.skipUnless(os.environ.get("NASUS_PERSONAL_CHROMIUM"), "Requires local Chromium.")
class AuthenticatedFlow(unittest.TestCase):
    def setUp(self):
        fixture = prior.UnseenLayouts()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.site = fixture.site
        for server in (self.site.ui, self.site.assets, self.site.answers):
            server.RequestHandlerClass = AuthenticatedChat

    def exercise(self, layout):
        from scripts import verify_personal_ui_agent as cli

        site = self.site
        output = Path(self.enterContext(TemporaryDirectory()))
        cli.exercise(site, layout, output, "offline")
        stats = json.loads((output / (layout + ".json")).read_text())
        self.assertTrue(stats["simulated_login"])
        self.assertEqual(stats["login"], site.auth_run.summary())
        self.assertEqual(site.f.calls, ["review"])
        self.assertEqual(stats["ui_requests"], len(site.requests_seen))
        codes = [row["code"] for observations in stats["login_observations"] for row in observations]
        expected = {"same401": "background_denial", "login-label": "login_label",
                    "sso": "sso_recovered", "transient-form": "sso_recovered"}.get(layout)
        if expected:
            self.assertIn(expected, codes)
        if layout == "cross401":
            self.assertNotIn("background_denial", codes)
        evidence = str(site.requests_seen) + str(stats) + (output / (layout + ".md")).read_text()
        for private in ("private-challenge", "private-value", "127.0.0.1", "春风轻拂", site.auth_run.original_id):
            self.assertNotIn(private, evidence)

    def test_new_chat_accepts_one_nonempty_reply_without_title(self):
        self.exercise("simple")

    def test_empty_assistant_response_is_not_a_pass_and_is_not_retried(self):
        site = self.site
        site.ui.layout = "simple"
        site.ui.simple_answer = "   "
        start_simple(site)
        with patch.object(cycle_ui_runner, "REPLY_SECONDS", 2):
            self.assertTrue(site.f.service.run_next())
        run, = site.f.read()["runs"]
        report = run["report"]
        self.assertEqual((report["passed"], report["unverified"], report["eligible"]), (0, 1, False))
        self.assertEqual(recovery.observed(site), {"new-click": 1, "first-send": 1, "id-visible": 1})
        self.assertEqual(list(site.chats.values()), [[("false", SIMPLE_QUERY)]])
        self.assertIn("未观察到独立且稳定的新回复", run["results"][0]["summary"])
        self.assertFalse(site.f.service.run_next())

    def test_ordinary_confirmed_window(self):
        self.exercise("normal")

    def test_unrelated_same_origin_fetch_401(self):
        self.exercise("same401")

    def test_navigation_login_label(self):
        self.exercise("login-label")

    def test_unrelated_cross_origin_fetch_401(self):
        self.exercise("cross401")

    def test_cross_origin_sso_returns_to_business_entry(self):
        self.exercise("sso")

    def test_login_form_clears_automatically(self):
        self.exercise("transient-form")

    def test_confirm_in_same_window_and_resume_second_case(self):
        self.exercise("resume")

    def test_expired_operation_keeps_window_and_requires_repeat_consent(self):
        p, f = self.site, self.site.f
        p.ui.layout = "operation401"
        p.start(login=True)
        auth = LoginRun(p)
        detail = p.run_cycle("waiting_login")
        self.assertEqual(auth.status()["state"], "pending")
        self.assertTrue(auth.same_window())
        self.assertIsNone(detail["runs"][0]["report"])
        diagnostic = detail["login_diagnostic"]
        self.assertEqual((diagnostic["code"], diagnostic["status"]), ("operation_denied", 401))
        self.assertTrue(diagnostic["write_uncertain"])

        async def user_returns():
            await auth.page.goto(p.url, wait_until="domcontentloaded")

        auth.manager._submit(user_returns)
        renewed = auth.manager.command(f.pid, "confirm", p.url, auth.status()["login_id"])
        self.assertEqual(renewed["state"], "ready")
        with self.assertRaises(Conflict):
            f.action("reauth", login_id=renewed["login_id"])
        self.assertFalse(f.service.run_next())
        self.assertEqual(f.read()["status"], "waiting_login")
        self.assertEqual(p.ui.calls.count(("GET", "/events/first-send")), 1)
        self.assertEqual(p.ui.calls.count(("POST", "/write-status")), 1)
        self.assertEqual(sum(m == "POST" for m, _ in p.answers.calls), 1)
        self.assertEqual(sum(map(len, p.chats.values())), 1)
