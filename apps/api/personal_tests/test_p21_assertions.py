"""P21 maps every supported assertion to the exact reviewed evidence that governs it."""
from copy import deepcopy
import unittest
from unittest.mock import patch

from apps.api.app.personal import (cycle_intent, cycle_quality, cycle_store, delegate_acceptance,
                                   delegate_assertions, delegate_checks, delegate_strategy)
from apps.api.personal_tests import test_delegate_flow, test_dialogue_clarifications as clarification
from apps.api.personal_tests.test_delegate_multiquote import CLICK, FILL, RESULT, assessed
from apps.api.personal_tests.test_delegate_p15_strategy import design
from apps.api.personal_tests.test_delegate_strategy import item, proposal
from apps.api.personal_tests.test_p19_dialogue import BRIEF, FIRST, cycle


class AssertionBindings(unittest.TestCase):
    def prepared(self, fragments, answers=()):
        requirement = "\n".join(fragments)
        c = cycle(requirement)
        d = c["delegation"] = assessed(requirement, [*fragments, *answers], answers)
        self.assertTrue(delegate_assertions.bind(d))
        self.assertTrue(delegate_acceptance.valid(d))
        return c

    def legacy(self):
        f = test_delegate_flow.DelegationTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        with f.ws.transaction(write=True) as db:
            db.execute("UPDATE designs SET requirement=? WHERE id='req'", ("需求：" + BRIEF,))
        f.start(allow_writes=True, prepare_sessions=True)
        with f.ws.transaction(write=True) as db:
            clarification.snapshot(db, f)
            return cycle_store.get(db, f.pid, f.id)

    def test_shared_amendment_changes_two_oracles_and_adds_no_submission(self):
        c = self.legacy()
        d = c["delegation"]
        old = deepcopy(d["acceptance"])
        self.assertTrue(delegate_assertions.bind(d))
        self.assertEqual(len(d["acceptance"]), 2)
        self.assertTrue(delegate_acceptance.valid(d))
        with patch.object(delegate_strategy, "design", side_effect=AssertionError("No model request")):
            rows = delegate_assertions.drafts(c)
        self.assertEqual(len(rows), 2)
        for index, (card, row, expected, amendment) in enumerate(zip(
                d["acceptance"], rows, ["巴黎", "木星"], [clarification.PLAIN, clarification.AGENT], strict=True)):
            self.assertEqual(card["id"], old[index]["id"])
            self.assertEqual(card["statement"], old[index]["statement"])
            self.assertTrue(all(span in card["evidence"] for span in old[index]["evidence"]))
            self.assertEqual(card["evidence"][-2], old[-1]["evidence"][0])
            self.assertEqual(card["evidence"][-1]["quote"], amendment)
            reply, changed, topic = card["assertions"]
            self.assertEqual((reply["type"], reply["value"], reply["evidence"]), ("expect_reply", expected, [1]))
            self.assertEqual((changed["type"], changed["evidence"]), ("expect_changed", [1, 2, 3]))
            self.assertEqual((topic["type"], topic["evidence"]), ("expect_topic", [1, 3, 4, 5, 6]))
            steps = cycle_intent.plan(row["content"], c["entry_path"])
            self.assertEqual(sum(s["action"] == "send" for s in steps), 1)
            self.assertTrue(delegate_assertions.matches(d, row["source"], steps))
            self.assertFalse(delegate_assertions.matches(d, row["source"], steps[:-1]))
            self.assertFalse(delegate_assertions.matches(d, row["source"], steps[:-1] + [
                dict(steps[-1], action="expect_text", value="法国")]))
        unchanged = deepcopy(d)
        self.assertTrue(delegate_assertions.bind(d))
        self.assertEqual(d, unchanged)

    def test_ambiguous_clarification_and_permission_are_independent(self):
        c = self.legacy()
        d = c["delegation"]
        for change in [dict(questions=["业务冲突"]), dict(decisions=[dict(status="excluded")]),
                       dict(decisions=[dict(status="resolved", answer=clarification.SHARED, criteria=["AC-003"])])]:
            with self.subTest(change=change):
                copy = dict(deepcopy(d), **change)
                delegate_assertions.bind(copy)
                self.assertEqual(len(copy["criteria"]), 3)
                self.assertFalse(delegate_assertions.drafts(dict(c, delegation=copy)))
        delegate_assertions.bind(d)
        for field in ("authorized", "browser_authorized", "allow_writes", "prepare_sessions"):
            self.assertFalse(delegate_assertions.drafts(dict(c, **{field: False})))
        self.assertFalse(delegate_assertions.drafts(dict(c, runs=[dict(results=[{}])])))
        self.assertFalse(delegate_assertions.drafts(dict(c, delegation=dict(d, response_unknown=True))))

    def test_unbound_qualifier_cannot_disappear_during_local_recovery(self):
        c = self.prepared([FIRST])
        d = c["delegation"]
        self.assertTrue(delegate_assertions.drafts(c))
        d["answers"].append("仅在灰度环境中运行。")
        self.assertTrue(delegate_acceptance.valid(d))
        self.assertFalse(delegate_assertions.drafts(c))

    def test_missing_or_modified_assertions_cannot_be_rebound_as_trusted(self):
        c = self.prepared([FIRST])
        d = c["delegation"]
        for mutate in (lambda a: a.pop("assertions"),
                       lambda a: a["assertions"].pop(),
                       lambda a: a["assertions"][0].update(value="木星"),
                       lambda a: a["assertions"][0].update(evidence=[True]),
                       lambda a: a["assertions"][0].update(step=2),
                       lambda a: a["assertions"].reverse()):
            with self.subTest(mutate=mutate):
                copy = deepcopy(d)
                mutate(copy["acceptance"][0])
                self.assertFalse(delegate_acceptance.valid(copy))
                self.assertFalse(delegate_assertions.bind(copy))
                self.assertFalse(delegate_assertions.drafts(dict(c, delegation=copy)))

    def test_multiple_ui_outcomes_are_bound_individually_and_checked_at_admission(self):
        c = self.prepared([FILL, CLICK], [RESULT, "提交按钮禁用。"])
        d = c["delegation"]
        card, = d["acceptance"]
        first, second = card["assertions"]
        self.assertEqual((first["type"], first["value"], first["evidence"]), ("expect_text", "订单列表", [3]))
        self.assertEqual((second["type"], second["selector"], second["evidence"]), ("expect_disabled", "提交", [4]))
        row, = delegate_assertions.drafts(c)
        source, content = row["source"], row["content"]
        misleading = deepcopy(content)
        misleading["steps"][0]["expected"] = RESULT
        with self.assertRaisesRegex(delegate_checks.NeedsInput, "浏览器断言"):
            delegate_checks.compile_case(None, c, dict(source=source, content=misleading), lambda *_: None)

    def test_equivalent_joined_outcomes_are_repaired_without_dropping_a_constraint(self):
        rule = "\n".join([CLICK, RESULT, "提交按钮禁用。"])
        grouped = "页面显示订单列表，提交按钮禁用"
        row, = design([item(rule)], [proposal(expected=grouped)])
        self.assertEqual(row["verdict"], "designed")
        self.assertTrue(row["normalized"])
        self.assertEqual(row["content"]["steps"][0]["expected"], RESULT + "\n提交按钮禁用")
        for changed in ("页面显示订单列表", grouped.replace("禁用", "可用"),
                        grouped.replace("订单列表", "历史列表"), "提交按钮禁用，页面显示订单列表"):
            with self.subTest(changed=changed):
                bad, = design([item(rule)], [proposal(expected=changed)])
                self.assertEqual(bad["verdict"], "unsupported")

    def test_step_order_survives_distinct_actions_with_identical_results(self):
        c = self.prepared(["点击“查询”按钮，页面显示“就绪”。", "点击“刷新”按钮，页面显示“就绪”。"])
        d = c["delegation"]
        first, second = d["acceptance"][0]["assertions"]
        self.assertEqual((first["step"], first["evidence"]), (1, [1]))
        self.assertEqual((second["step"], second["evidence"]), (2, [2]))
        row, = delegate_assertions.drafts(c)
        steps = cycle_intent.plan(row["content"], "/")
        self.assertTrue(delegate_assertions.matches(d, row["source"], steps))
        steps[-1]["source_step"] = 1
        self.assertFalse(delegate_assertions.matches(d, row["source"], steps))

    def test_explicit_http_checks_keep_json_types_and_write_scope(self):
        for method in ["GET /delivery", 'POST /delivery {"name":"item"}']:
            with self.subTest(method=method):
                c = self.prepared([method, "返回 HTTP 200，", "available = true。"])
                d = c["delegation"]
                checks = d["acceptance"][0]["assertions"]
                self.assertEqual([a["type"] for a in checks], ["expect_status", "expect_json"])
                self.assertEqual([a["evidence"] for a in checks], [[2], [3]])
                self.assertEqual(checks[-1]["value"], "true")
                if method.startswith("POST"):
                    self.assertFalse(delegate_assertions.drafts(dict(c, allow_writes=False)))
                steps = [dict(method=method.split()[0], status=200, field="available", expected=True)]
                self.assertTrue(delegate_assertions.matches(d, d["criteria"][0], steps))
                steps[0]["expected"] = 1
                self.assertFalse(delegate_assertions.matches(d, d["criteria"][0], steps))

    def test_report_rechecks_bindings_and_preserves_legacy_cycles(self):
        f = test_delegate_flow.DelegationTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        f.start()
        detail = f.run_once("awaiting_signoff")
        d = detail["delegation"]
        report = detail["runs"][-1]["report"]
        self.assertIn("AC-001-A01", report["markdown"])
        self.assertIn("核对 JSON 字段", report["markdown"])
        legacy = deepcopy(detail)
        legacy["delegation"].pop("assertion_version")
        legacy["delegation"]["acceptance"][0].pop("assertions")
        self.assertTrue(cycle_quality.make_report(legacy, legacy["runs"][-1])["eligible"])
        d["acceptance"][0]["assertions"][0]["evidence"] = [2]
        damaged = cycle_quality.make_report(detail, detail["runs"][-1])
        self.assertFalse(damaged["eligible"])
        self.assertEqual(damaged["coverage"][0]["status"], "unverified")
