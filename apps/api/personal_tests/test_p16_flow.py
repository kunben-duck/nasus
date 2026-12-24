"""Exercise the public cycle, independent review, evidence replay and release gate."""
from http.server import ThreadingHTTPServer
import os
from threading import Thread
import unittest
from unittest.mock import Mock, patch

from apps.api.app.personal import controller_actions, cycle_events, cycle_ui_runner
from apps.api.app.personal.storage import Conflict
from apps.api.personal_tests import test_delegate_p14 as fixtures, test_p16_browser


class DynamicFlow(unittest.TestCase):
    def setUp(self):
        self.plan = fixtures.StrategyFlow()
        self.addCleanup(self.plan.doCleanups)
        self.plan.setUp()
        self.f = self.plan.f

    @unittest.skipUnless(os.environ.get("NASUS_PERSONAL_CHROMIUM"), "Requires local Chromium.")
    def test_authorized_standalone_upload_among_other_unavailable_features(self):
        qa = ThreadingHTTPServer(("127.0.0.1", 0), test_p16_browser.Site)
        self.addCleanup(qa.server_close)
        qa.calls, qa.writes = [], []
        Thread(target=qa.serve_forever, args=(0.03,), daemon=True).start()
        self.addCleanup(qa.shutdown)
        self.plan.rules = [fixtures.READ, fixtures.UPLOAD,
                           "模拟断网后，网络指示器显示离线。", "模拟超时后，页面显示重试。"]
        self.plan.start(url=f"http://127.0.0.1:{qa.server_port}/", allow_writes=True)
        detail = self.f.run_once("blocked")
        d = detail["delegation"]
        self.assertEqual(d["questions"], [])
        self.assertEqual(d["stage"], "execution", d)
        self.assertIn("review", self.f.calls)
        self.assertEqual([s.get("execution_status", s["status"]) for s in d["scenarios"]],
                         ["passed", "passed", "blocked", "blocked"], d)
        self.assertEqual([path for path, _ in qa.writes], ["/upload"])
        self.assertIn(b"[Content_Types].xml", qa.writes[0][1])
        report = detail["runs"][-1]["report"]
        self.assertEqual([row["status"] for row in report["coverage"]],
                         ["passed", "passed", "unverified", "unverified"])
        self.assertFalse(report["eligible"])
        for scene in d["scenarios"][2:]:
            self.assertTrue(scene["reason"] and scene["suggestion"])
            self.assertIn(scene["reason"], report["markdown"])
        with self.f.ws.transaction() as db:
            events = cycle_events.events(db, self.f.id)
        activity = d["scenarios"][1]["activity_id"]
        self.assertTrue(any(e["kind"] == "execution.step" and e["activity_id"] == activity for e in events))
        self.assertTrue(any("合成测试文件" in e["text"] for e in events))
        self.assertFalse(self.f.service.run_next())
        self.assertEqual(len(qa.writes), 1)

    def test_no_viable_scenarios_keeps_each_diagnostic_and_authorization(self):
        self.plan.rules = [fixtures.UPLOAD, "模拟断网后，网络指示器显示离线。", "模拟超时后，页面显示重试。"]
        def hook(phase, user, result):
            self.plan.hook(phase, user, result)
            if phase == "planning":
                result["points"] = [dict(title="上传验证", source="AC-001")]
        self.f.hook = hook
        self.plan.start()
        d = self.f.run_once("blocked")["delegation"]
        self.assertEqual(d["questions"], [])
        self.assertIn("3 项受限", d["issue"], d)
        self.assertEqual([s["status"] for s in d["scenarios"]], ["blocked"] * 3)
        for scene, keyword in zip(d["scenarios"], ["未授权", "断网", "超时"], strict=True):
            self.assertIn(keyword, scene["reason"])
            self.assertTrue(scene["suggestion"])
        self.assertFalse(self.f.read()["allow_writes"])
        self.f.visit.assert_not_called()

    def test_read_cases_restrict_grant_even_with_login_and_reject_changed_plan(self):
        scene = dict(rule="导出", status="ready", access="read")
        cycle = dict(authorized=True, allow_writes=True, browser_authorized=True, entry_path="/",
                     origin="http://127.0.0.1", delegation=dict(deferred_criteria=[{}], scenarios=[scene]))
        steps = [dict(method="UI", action="open"), dict(method="UI", action="download", selector="导出")]
        case = dict(basis="导出", auto_ui=True, steps=steps)
        service = Mock()
        with patch("apps.api.app.personal.browser_environment.preference", return_value=("", 1)), \
                patch.object(cycle_ui_runner, "execute") as anonymous:
            controller_actions.run_ui(service, cycle, case, None, None)
            self.assertFalse(anonymous.call_args.kwargs["allow_writes"])
        cycle["login_required"] = True
        controller_actions.run_ui(service, cycle, case, None, None)
        self.assertFalse(service.logins.execute_ui.call_args.args[0]["allow_writes"])
        self.assertTrue(cycle["allow_writes"])
        steps.append(dict(method="UI", action="send", value="不在计划内"))
        with self.assertRaises(Conflict):
            controller_actions.run_ui(service, cycle, case, None, None)
        service.logins.execute_ui.assert_called_once()

    def test_repair_cannot_duplicate_or_retarget_a_write(self):
        source = 'POST /draft 请求体 {"name":"nasus"} 返回 HTTP 200。'
        scene = dict(rule=source, status="ready", access="write")
        steps = [dict(method="POST", path="/draft", body=dict(name="nasus"))]
        work = dict(rows=[dict(source=source)], partial_writes={source: steps})
        cycle = dict(authorized=True, allow_writes=True, _work=work,
                     delegation=dict(deferred_criteria=[{}], scenarios=[scene]))
        self.assertTrue(controller_actions.partial_access(cycle, source, steps))
        with self.assertRaisesRegex(Conflict, "计划"):
            controller_actions.partial_access(cycle, source, [dict(steps[0], path="/other")])
        work["rows"].append(dict(source=source))
        with self.assertRaisesRegex(Conflict, "重复"):
            controller_actions.partial_access(cycle, source, steps)
        cycle.pop("_work")
        cycle["cases"] = [dict(basis=source), dict(basis=source)]
        with self.assertRaisesRegex(Conflict, "重复"):
            controller_actions.partial_access(cycle, source, steps)
