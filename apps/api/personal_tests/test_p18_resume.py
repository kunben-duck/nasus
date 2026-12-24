"""Offline regression for the original 22-condition conversation cycle."""
from collections import Counter
from time import monotonic
import unittest
from unittest.mock import patch

from apps.api.app.personal import cycle_ui_runner
from apps.api.app.personal.storage import Conflict
from apps.api.personal_tests import test_p18_grant, test_p18_resources


class ResumeConversationCycle(unittest.TestCase):
    def test_grant_resumes_twenty_one_independent_sessions_with_one_report_gap(self):
        fixture = test_p18_grant.GrantFlow()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        f, plan = fixture.f, fixture.plan
        rules = [test_p18_resources.turn(i) for i in range(1, 22)]
        plan.rules = [*rules, "模拟断网后，网络指示器显示离线。"]

        def propose(phase, user, result):
            plan.hook(phase, user, result)
            if phase == "planning":
                cards = user["context"]["reviewed_conditions"]
                result["points"] = [dict(title="核对会话标题 " + c["id"], source=c["id"]) for c in cards]

        def execute(origin, case, progress, *, allow_writes, **kwargs):
            start = monotonic()
            self.assertTrue(allow_writes)
            origin, steps = cycle_ui_runner._validate_case(origin, case, allow_writes)
            key = case["environment"]["instance"]
            self.assertEqual(case["environment"]["mode"], "fresh")
            case["_instances"].bind(origin, key, "offline-" + key)
            case["_prepare_event"]("已独立准备测试会话")
            evidence = []
            for index, step in enumerate(steps, 1):
                evidence.append(cycle_ui_runner._evidence(step, index, "passed", "核对通过", start))
                progress(evidence[-1])
            return cycle_ui_runner._result(case, evidence, start)

        f.hook = propose
        with patch.object(cycle_ui_runner, "execute", side_effect=execute) as browser:
            plan.start()
            before = f.run_once("blocked")
            self.assertIn("共 22 项受限", before["delegation"]["issue"])
            self.assertTrue(before["can_grant_writes"])
            self.assertFalse(before["cases"])
            browser.assert_not_called()
            fixture.authorize(before, prepare_sessions=True)
            after = f.run_once("blocked")
            self.assertEqual(after["id"], before["id"])
            self.assertTrue(after["allow_writes"] and after["prepare_sessions"])
            self.assertEqual(f.calls.count("analysis"), 1)
            self.assertEqual(after["delegation"]["stage"], "execution", after["delegation"]["issue"])
            run, = after["runs"]
            self.assertEqual(run["id"], before["runs"][0]["id"])
            calls = [call.args[1] for call in browser.call_args_list]
            self.assertCountEqual([case["basis"] for case in calls], rules)
            self.assertEqual(Counter(c["environment"]["instance"] for c in calls),
                             Counter(f"AC-{i:03d}" for i in range(1, 22)))
            self.assertEqual(len({r["case_id"] for r in run["results"]}), 21)
            report = run["report"]
            self.assertEqual([row["status"] for row in report["coverage"]], ["passed"] * 21 + ["unverified"])
            self.assertFalse(report["eligible"])
            self.assertFalse(after["delegation"]["questions"])
            with self.assertRaises(Conflict):
                f.action("sign", name="复核人", note="覆盖不全", report_id=report["id"])
            with self.assertRaises(Conflict):
                fixture.authorize(after)
            self.assertFalse(f.service.run_next())
            self.assertEqual(browser.call_count, 21)
            f.visit.assert_not_called()
