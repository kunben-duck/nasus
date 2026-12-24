"""Offline P5 login handoffs, preserving cycle evidence and the manual release gate."""
import asyncio
from contextlib import asynccontextmanager
import unittest
from unittest.mock import AsyncMock, Mock, patch

from apps.api.app.personal import cycle_events, cycle_login, cycle_store as store, delegate_store
from apps.api.app.personal.storage import Conflict, new_id
from apps.api.personal_tests import test_delegate_flow as fixture

ORIGIN = "http://127.0.0.1:8181"
WRITE = ('POST /orders {"city":"上海"}', "HTTP 201")
READ = ("GET /delivery", "HTTP 200，available = true")


class DriverStartup(unittest.IsolatedAsyncioTestCase):
    async def test_immediate_forget_during_driver_startup_closes_driver_without_loading_site(self):
        started, proceed = asyncio.Event(), asyncio.Event()
        released = []

        @asynccontextmanager
        async def starting():
            started.set()
            await proceed.wait()
            try:
                yield object()
            finally:
                released.append(True)

        window = cycle_login._Window(ORIGIN)
        with patch("playwright.async_api.async_playwright", starting), patch.object(cycle_login, "_launch") as launch:
            window.opener = asyncio.create_task(window.open("/qa"))
            await asyncio.wait_for(started.wait(), timeout=5)
            closing = asyncio.create_task(window.expire())
            await asyncio.sleep(0)
            self.assertEqual(window.state, "expired")
            proceed.set()
            await asyncio.wait_for(asyncio.gather(closing, window.expire()), timeout=5)
            launch.assert_not_called()
            self.assertEqual(released, [True])
            self.assertTrue(window.closed.is_set())


class LoginWindows(unittest.TestCase):
    """Exercise the real project registry and event loop without a desktop."""
    def setUp(self):
        self.manager = cycle_login.LoginManager()
        self.addCleanup(self.manager.close)
        self.page = Mock(url=ORIGIN + "/qa", goto=AsyncMock(), set_content=AsyncMock(),
                         wait_for_load_state=AsyncMock())
        self.page.goto.side_effect = lambda url, **_: setattr(self.page, "url", url)
        self.page.is_closed.return_value = False
        self.page.context = Mock(pages=[self.page], route=AsyncMock(), route_web_socket=AsyncMock())

        async def open_window(window, path):
            window.page = self.page
            window.state = "pending"
        self.enterContext(patch.object(cycle_login._Window, "open", open_window))
        self.enterContext(patch("apps.api.app.personal.cycle_login_ui.is_login", return_value=False))

    def test_reject_callback_parameters_even_in_hash_routes(self):
        for suffix in ("?code=example", "?state=example", "?TICKET=example", "?%63ode=example",
                       "?SAMLResponse=example", "#/return?RelayState=example", "#/return?code=example"):
            with self.subTest(suffix=suffix), self.assertRaises(Conflict) as error:
                self.manager.command("a", "open", ORIGIN + "/qa" + suffix)
            self.assertNotIn("example", str(error.exception))
        self.assertEqual(self.manager.command("a", "status", ORIGIN)["state"], "none")

    def test_explicit_confirmation_binding_and_forget(self):
        command = self.manager.command
        window = command("a", "open", ORIGIN + "/qa")["login_id"]
        self.assertEqual(command("a", "open", ORIGIN + "/other")["login_id"], window)
        with self.assertRaises(cycle_login.LoginRequired):
            self.manager.require("a", ORIGIN, window)
        self.page.url = ORIGIN + "/qa?code=example"
        with self.assertRaises(Conflict):
            command("a", "confirm", ORIGIN, window)
        self.page.url = ORIGIN + "/qa"
        self.assertEqual(command("a", "confirm", ORIGIN, window)["state"], "ready")
        self.manager.require("a", ORIGIN, window)
        for project, url in (("b", ORIGIN), ("a", "http://qa.example.com:8181"),
                             ("a", "http://127.0.0.1:8182"), ("a", "https://127.0.0.1:8181")):
            with self.subTest(project=project, url=url):
                self.assertEqual(command(project, "status", url)["state"], "none")
                with self.assertRaises(cycle_login.LoginRequired):
                    self.manager.require(project, url, window)
                with self.assertRaises(Conflict):
                    command(project, "forget", url, window)
        self.assertEqual(command("a", "forget", ORIGIN, window)["state"], "none")
        with self.assertRaises(cycle_login.LoginRequired):
            self.manager.require("a", ORIGIN, window)
        self.assertNotEqual(command("a", "open", ORIGIN)["login_id"], window)
        with self.assertRaises(Conflict):
            command("a", "forget", ORIGIN, window)

    def test_restart_never_restores_windows_or_prior_authorization(self):
        window = self.manager.command("a", "open", ORIGIN)["login_id"]
        self.manager.command("a", "confirm", ORIGIN, window)
        self.manager.close()
        with self.assertRaises(cycle_login.LoginRequired):
            self.manager.require("a", ORIGIN, window)
        restarted = cycle_login.LoginManager()
        self.addCleanup(restarted.close)
        self.assertEqual(restarted.command("a", "status", ORIGIN)["state"], "none")
        with self.assertRaises(cycle_login.LoginRequired):
            restarted.require("a", ORIGIN, window)


class LoginCycles(unittest.TestCase):
    def setUp(self):
        self.flow = f = fixture.DelegationTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.worker = f.service
        self.windows = self.enterContext(patch.object(self.worker, "logins", autospec=True))
        self.windows.require.side_effect = self.require
        self.windows.read_build.side_effect = self.probe
        self.windows.execute_http.side_effect = self.execute
        self.window = new_id()
        self.build = "v1"
        self.passed = True
        self.sent = []

    def require(self, project, origin, login_id):
        if not self.window or (project, origin, login_id) != (self.flow.pid, ORIGIN, self.window):
            raise cycle_login.LoginRequired()

    def probe(self, cycle):
        self.require(cycle["project_id"], cycle["origin"], cycle["_login_id"])
        return self.build

    def execute(self, cycle, case, progress):
        self.require(cycle["project_id"], cycle["origin"], cycle["_login_id"])
        step, = case["steps"]
        self.sent.append((self.window, step["method"], step["path"]))
        status = "passed" if self.passed else "failed"
        item = dict(index=1, method=step["method"], path=step["path"], expected="HTTP " + str(step["status"]),
                    status=status, actual="测试结果", duration_ms=1)
        progress(item)
        return dict(case_id=case["case_id"], status=status, summary="执行完成", steps=[item], duration_ms=1)

    def waiting(self, resume):
        d = self.flow.read()
        self.assertEqual((d["status"], d["login_resume"]), ("waiting_login", resume))
        self.assertTrue(d["login_message"])
        self.assertIsNone(d["signature"])
        self.assertFalse(self.worker.poll_next())
        self.assertFalse(self.worker.run_next())
        self.flow.visit.assert_not_called()
        with self.flow.ws.transaction() as db:
            rows = cycle_events.events(db, self.flow.id)
            self.assertTrue(any("登录" in row["text"] for row in rows))
            self.assertFalse(any(row["kind"] == "release.signed" for row in rows))
        return d

    def plan(self, *pairs):
        sources = [a + (" 返回 " if e.startswith("HTTP ") else "，") + e + "。" for a, e in pairs]
        with self.flow.ws.transaction(write=True) as db:
            db.execute("UPDATE designs SET requirement=? WHERE id='req'", ("\n".join(sources),))

        def generate(phase, user, data):
            if phase == "analysis":
                data.update(criteria=sources)
            elif phase == "planning":
                data.update(points=[dict(title=f"业务{i}", source=s) for i, s in enumerate(sources, 1)])
            elif phase == "generation":
                data.update(items=[dict(number=i, cases=[dict(title=f"业务{i}", precondition="", steps=[
                    dict(action=a, expected=e)])]) for i, (a, e) in enumerate(pairs, 1)])
        self.flow.hook = generate

    def test_prior_anonymous_receipts_and_opt_in_only(self):
        # Receipts from the previous P5 release still identify the same commands after upgrade.
        base = dict(url=ORIGIN + "/qa", authorized=True, browser_authorized=True)
        commands = [
            (store.Action(action="pause", revision=1), "task",
             "9611c3c64d360d36d646e7014742d11e0d2a18e110db7a0ebefe69212b7cad24"),
            (store.Delegate(design_id="req", design_revision=1, **base), None,
             "30dd4353947e545339127a2104f7fd65a09168d60b4a4fff23473b52c0c92596"),
            (store.AutoStart(cases=[dict(case_id="case", revision=1, design_revision=1)], **base), None,
             "5a142a45ed988b205ee6294e98ac9621e91bd708b2bee3262b3203a6f75ea224"),
        ]
        for command, identifier, expected in commands:
            self.assertEqual(store.fingerprint("project", identifier, command), expected)
        self.flow.start()
        self.flow.run_once("awaiting_signoff")
        self.flow.visit.assert_called_once()
        self.windows.execute_http.assert_not_called()
        self.windows.execute_ui.assert_not_called()

    def test_scope_consent_private_window_and_receipt_replay(self):
        f = self.flow
        for change in (dict(url="http://127.0.0.1:8182"), dict(url="https://127.0.0.1:8181"),
                       dict(browser_authorized=False), dict(authorized=False)):
            with self.subTest(change=change), self.assertRaises(Conflict):
                f.start(login_id=self.window, **change)
        with f.ws.transaction(write=True) as db:
            db.execute("INSERT INTO designs(id,project_id,status,requirement) VALUES('req2',?,'draft',?)",
                       (f.other, fixture.SOURCE))
        other = store.Delegate(url=ORIGIN, design_id="req2", design_revision=1,
                               authorized=True, browser_authorized=True, login_id=self.window)
        with self.assertRaises(Conflict):
            self.worker.dispatch(f.other, other, new_id())
        self.assertFalse(self.worker.run_next())
        key = new_id()
        window = self.window
        f.hook = lambda phase, user, data: self.assertNotIn(window, str(user))
        identifier = f.start(key, login_id=window)
        d = f.run_once("awaiting_signoff")
        self.assertEqual(self.sent, [(window, "GET", "/delivery")])
        self.assertTrue(d["login_required"])
        with f.ws.transaction() as db:
            defaults = delegate_store.defaults(db, f.pid)
            summaries = store.summaries(db, f.pid)
            events = cycle_events.events(db, f.id)
        self.assertTrue(defaults["login_required"])
        self.assertTrue(summaries[0]["login_required"])
        self.assertNotIn(window, str([defaults, summaries, events, d]))
        self.window = new_id()
        self.assertEqual(f.start(key, login_id=window), identifier)
        with self.assertRaises(Conflict):
            f.start(key, login_id=self.window)
        self.assertFalse(self.worker.run_next())

    def test_permission_to_login_does_not_authorize_writes(self):
        self.plan(WRITE)
        self.flow.start(login_id=self.window)
        d = self.flow.run_once("blocked")
        self.assertIn("未授权", str(d["delegation"]["questions"]))
        self.assertFalse(d["cases"])
        self.windows.execute_http.assert_not_called()
        self.flow.visit.assert_not_called()

    def test_serial_reads_recheck_source_before_each_new_case(self):
        self.plan(READ, ("GET /orders", "HTTP 200，available = true"))

        def change_source(cycle, case, progress):
            result = self.execute(cycle, case, progress)
            with self.flow.ws.transaction(write=True) as db:
                db.execute("UPDATE designs SET revision=revision+1 WHERE id='req'")
            return result

        self.windows.execute_http.side_effect = change_source
        self.flow.start(login_id=self.window)
        d = self.flow.run_once("stale")
        self.assertEqual(len(d["cases"]), 2)
        self.assertEqual(self.sent, [(self.window, "GET", "/delivery")])
        self.assertFalse(d["runs"][0]["report"]["eligible"])

    def test_expired_browser_case_never_falls_back_to_anonymous_or_files_a_defect(self):
        self.plan(("在城市输入框输入“上海”，点击“查询”按钮", "页面显示“可配送”"))
        self.windows.execute_ui.side_effect = cycle_login.LoginRequired()
        self.flow.start(login_id=self.window)
        with patch("apps.api.app.personal.cycle_ui_runner.execute") as anonymous:
            self.flow.run_once("waiting_login")
            anonymous.assert_not_called()
        d = self.waiting("queued")
        self.windows.execute_ui.assert_called_once()
        self.assertFalse(d["issues"])
        self.assertFalse(d["runs"][0]["results"])
        with self.flow.ws.transaction() as db:
            events = cycle_events.events(db, self.flow.id)
            self.assertFalse(any(e["kind"] in {"browser.frame", "issue.updated", "report.created"} for e in events))
        with self.flow.ws.transaction(write=True) as db:
            db.execute("UPDATE designs SET revision=revision+1 WHERE id='req'")
        self.window = new_id()
        with self.assertRaises(Conflict):
            self.flow.action("reauth", login_id=self.window)
        self.assertEqual(self.flow.read()["status"], "stale")

    def test_expiry_during_execution_requires_explicit_confirmation_and_skips_finished_case(self):
        self.plan(WRITE, READ)
        f = self.flow
        first = self.window

        def expire(cycle, case, progress):
            if self.sent:
                self.window = None
                raise cycle_login.LoginRequired()
            return self.execute(cycle, case, progress)

        self.windows.execute_http.side_effect = expire
        f.start(login_id=first, allow_writes=True)
        f.run_once("waiting_login")
        d = self.waiting("queued")
        self.assertFalse(d["issues"])
        run, = d["runs"]
        self.assertEqual(len(run["results"]), 1)
        self.assertIsNone(run["report"])
        self.window = new_id()
        for action, args in (("retry", {}), ("resume", {}), ("regress", dict(build="other")),
                             ("reauth", dict(login_id=self.window)),
                             ("reauth", dict(login_id=first, confirm_repeat=True))):
            with self.subTest(action=action, args=args), self.assertRaises(Conflict):
                f.action(action, **args)
        self.assertFalse(self.worker.run_next())
        self.windows.execute_http.side_effect = self.execute
        f.action("reauth", login_id=self.window, confirm_repeat=True)
        final = f.run_once("awaiting_signoff")
        fresh, = final["runs"]
        self.assertEqual(fresh["id"], run["id"])
        self.assertEqual(fresh["report"]["passed"], 2)
        self.assertEqual(self.sent, [(first, "POST", "/orders"), (self.window, "GET", "/delivery")])
        self.assertEqual(f.calls, ["analysis", "planning", "generation", "review"])

    def test_post_run_probe_expiry_never_repeats_completed_work(self):
        f = self.flow
        self.windows.read_build.side_effect = ["v1", cycle_login.LoginRequired()]
        f.start(login_id=self.window, build_path="/version")
        f.run_once("waiting_login")
        d = self.waiting("queued")
        self.assertFalse(d["issues"])
        self.assertEqual(len(d["runs"][0]["results"]), 1)
        self.windows.read_build.side_effect = self.probe
        self.window = new_id()
        f.action("reauth", login_id=self.window)
        f.run_once("awaiting_signoff")
        self.assertEqual(len(self.sent), 1)

    def test_poll_expiry_keeps_bug_open_until_the_new_build_passes(self):
        f = self.flow
        self.passed = False
        f.start(login_id=self.window, build_path="/version", auto_regress=True)
        first = f.run_once("waiting_fix")
        issue, = first["issues"]
        self.assertEqual(issue["state"], "open")
        self.window = None
        self.assertTrue(self.worker.poll_next())
        paused = self.waiting("waiting_fix")
        self.assertEqual(paused["issues"], first["issues"])
        self.assertEqual(paused["runs"], first["runs"])
        self.window = new_id()
        f.action("reauth", login_id=self.window)
        self.assertEqual(f.read()["status"], "waiting_fix")
        self.build, self.passed = "v2", True
        self.assertTrue(self.worker.poll_next())
        final = f.run_once("awaiting_signoff")
        self.assertEqual([r["build"] for r in final["runs"]], ["v1", "v2"])
        closed, = final["issues"]
        self.assertEqual((closed["id"], closed["state"]), (issue["id"], "closed"))
        self.assertEqual(self.sent[-1], (self.window, "GET", "/delivery"))
        self.assertEqual(f.calls.count("analysis"), 1)

    def test_signing_probe_expiry_requires_a_new_human_decision(self):
        f = self.flow
        f.start(login_id=self.window, build_path="/version")
        initial = f.run_once("awaiting_signoff")
        report_id = initial["runs"][0]["report"]["id"]
        self.window = None
        f.action("sign", report_id=report_id, name="签署人", note="首次决定")
        self.waiting("awaiting_signoff")
        self.window = new_id()
        f.action("reauth", login_id=self.window)
        self.assertEqual(f.read()["status"], "awaiting_signoff")
        self.assertIsNone(f.read()["signature"])
        self.build = "v2"
        with self.assertRaises(Conflict):
            f.action("sign", report_id=report_id, name="签署人", note="构建已变化")
        self.build = "v1"
        f.action("sign", report_id=report_id, name="签署人", note="重新核对")
        self.assertEqual(f.read()["signature"]["note"], "重新核对")
        self.assertEqual(len(self.sent), 1)
