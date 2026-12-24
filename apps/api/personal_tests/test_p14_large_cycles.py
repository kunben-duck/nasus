"""The full delegated scope survives admission, execution and human sign-off."""
import json
import sqlite3
from unittest import TestCase
from unittest.mock import patch

from apps.api.app.personal import (agent_model, cycle_events, cycle_store, cycle_ui_runner, delegate_checks,
                                   delegate_coverage, delegate_decision_review, delegate_model, delegate_scope)
from apps.api.app.personal.storage import Conflict
from apps.api.personal_tests import test_delegate_flow as fixture, test_delegate_ui as ui
from apps.api.personal_tests.test_delegate_autonomy import group, source


class LargeCycles(TestCase):
    def setUp(self):
        self.flow = f = fixture.DelegationTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.rules = [source(i) for i in range(1, 52)]
        self.link = "点击“查询入口”链接，页面显示“可配送地区”。"
        self.brief = "\n".join(self.rules + [self.link])
        with f.ws.transaction(write=True) as db:
            db.execute("UPDATE designs SET requirement=? WHERE id='req'", (self.brief,))

    def test_every_authorized_case_in_the_report_and_output_beyond_fifty(self):
        f = self.flow
        checked = []

        def review(phase, user, data):
            self.assertEqual(phase, "review")
            checked.extend(case["source"] for case in user["cases"])

        f.hook = review
        with patch.object(cycle_ui_runner, "execute", side_effect=ui.CompoundDeliveryTests().browser_result) as browser:
            f.start()
            result = f.run_once("awaiting_signoff")
        rules = self.rules + [self.link]
        self.assertCountEqual(checked, rules)
        self.assertEqual(f.visit.call_count, len(self.rules))
        browser.assert_called_once()
        self.assertEqual([case["basis"] for case in result["cases"]], rules)
        run, = result["runs"]
        ids = [case["case_id"] for case in result["cases"]]
        self.assertEqual(run["case_ids"], ids)
        self.assertCountEqual([r["case_id"] for r in run["results"]], ids)
        self.assertEqual(run["report"]["passed"], len(rules))
        self.assertEqual([c["criterion"] for c in run["report"]["coverage"]], rules)
        self.assertFalse(result["signature"])
        with f.ws.transaction() as db:
            # Simulate a low platform-dependent SQLite parameter limit.
            db.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 16)
            self.assertEqual([c["case_id"] for c in cycle_store.candidates(db, f.pid, ids)], ids)
            self.assertFalse(cycle_store.stale(db, cycle_store.get(db, f.pid, f.id)))
            events = []
            while batch := cycle_events.events(db, f.id, after=events[-1]["seq"] if events else 0):
                events.extend(batch)
            self.assertEqual(sum(e["kind"] == "execution.result" for e in events), len(rules))
            last = db.execute("SELECT criteria FROM points WHERE design_id=? ORDER BY rowid DESC LIMIT 1",
                              (f.id,)).fetchone()
            self.assertEqual(json.loads(last[0]), [len(rules)])
        f.action("sign", name="审核人", note="已核对全部验收条件", report_id=run["report"]["id"])
        self.assertEqual(f.read()["status"], "released")

    def test_previous_authorization_never_expands_on_resume(self):
        f = self.flow
        f.start()
        with f.ws.transaction(write=True) as db:
            cycle = cycle_store.get(db, f.pid, f.id)
            cycle["delegation"].pop("batched_planning")
            cycle_store.save(db, cycle)
        with patch.object(cycle_ui_runner, "execute") as browser:
            blocked = f.run_once("blocked")
        self.assertTrue(blocked["delegation"]["requires_new_cycle"])
        self.assertFalse(blocked["cases"])
        browser.assert_not_called()
        f.visit.assert_not_called()
        with f.ws.transaction() as db:
            self.assertFalse(db.execute("SELECT 1 FROM cases").fetchone())

    def test_large_model_order_must_still_be_a_complete_permutation(self):
        items = [dict(number=i) for i in range(1, 54)]
        order = [i["number"] for i in reversed(items)]
        with patch.object(agent_model, "_complete") as complete:
            complete.return_value.tool_calls = []
            for proposal in (order, order[:-1], [*order[:-1], order[0]], [*order[:-1], 54]):
                schedule = dict(order=proposal, parallelism=3)
                complete.return_value.content = json.dumps(schedule)
                actual = delegate_model.schedule(None, "", items)
                self.assertEqual(actual, schedule if proposal == order else None)

    def test_large_scope_does_not_silence_late_errors_or_relax_manual_selection(self):
        f = self.flow
        rows = [dict(point=rule, source=rule, content=group(i, 1)["cases"][0])
                for i, rule in enumerate(self.rules, 1)]
        with self.assertRaisesRegex(delegate_checks.NeedsInput, "第 51 条"):
            delegate_checks.coverage(self.rules, rows[:-1])
        with f.ws.transaction(write=True) as db:
            invalid = [*rows[:-1], dict(rows[-1], source="未授权操作")]
            with self.assertRaises(Conflict):
                delegate_scope.publish(db, f.pid, "req", 1, self.brief, invalid, "invalid")
            self.assertFalse(db.execute("SELECT 1 FROM cases").fetchone())
            refs = delegate_scope.publish(db, f.pid, "req", 1, self.brief, rows, "valid")
            manual = dict(project_id=f.pid, cases=[], auto_ui=True)
            with self.assertRaisesRegex(Conflict, "50"):
                cycle_store.bind(db, manual, refs, browser_authorized=True)
            delegated = dict(manual, delegation={"batched_planning": True})
            with self.assertRaisesRegex(Conflict, "重复"):
                cycle_store.bind(db, delegated, refs + [refs[-1]], browser_authorized=True)
            with self.assertRaisesRegex(Conflict, "授权"):
                cycle_store.bind(db, delegated, refs, browser_authorized=False)
            self.assertFalse(delegated["cases"])

    def test_navigation_and_decision_references_preserve_all_conditions(self):
        rules = [f"点击“入口{i}”链接，页面显示“第{i}页”。" for i in range(1, 56)]
        cycle = dict(authorized=True, browser_authorized=True,
                     delegation=dict(p6=True, requirement="\n".join(rules), answers=[]))
        self.assertEqual(delegate_coverage.explicit_navigation(cycle), rules)
        self.assertFalse(delegate_coverage.explicit_navigation(dict(cycle, allow_writes=True)))
        ids = [f"AC-{i:03d}" for i in range(1, 56)]
        decision = delegate_decision_review._Review(id="Q-001", verdict="missing", reason="业务状态未定义", criteria=ids)
        self.assertEqual(decision.criteria, ids)
