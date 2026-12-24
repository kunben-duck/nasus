"""Exercise P15 through transport, SQLite checkpoints, real dispatcher and release checks."""
import unittest
from unittest.mock import patch

from apps.api.app.personal import (cycle_events, cycle_quality, cycle_store, delegate_checks, delegate_http,
                                    delegate_runtime, provider)
from apps.api.app.personal.storage import Conflict
from apps.api.personal_tests import test_delegate_p14 as fixture

READ = fixture.READ
REGION = "GET /region 返回 HTTP 200，enabled = true。"
INVENTORY = "GET /inventory 返回 HTTP 200，stock = true。"
QUERY = "用户点击“查询”按钮，页面显示“已就绪”。"
REFRESH = "用户点击“刷新”按钮，页面显示“新进度”。"


def strategy(key, action="查询", text="已就绪"):
    return dict(id=key, verdict="designed", reason="验证页面结果", content=dict(
        title="核对" + action, precondition="", steps=[dict(
            action=f"点击“{action}”按钮", expected=f"页面显示“{text}”")]))


class ScenarioFlow(unittest.TestCase):
    def setUp(self):
        self.fixture = fixture.StrategyFlow()
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()
        self.f = self.fixture.f

    def start(self, rules, **kwargs):
        self.fixture.rules = rules
        self.fixture.start(**kwargs)

    def events(self):
        with self.f.ws.transaction() as db:
            return cycle_events.events(db, self.f.id)

    def test_upgrading_queued_cycle_without_strategy_or_scenario_fields(self):
        self.start([READ, fixture.UPLOAD])
        with self.f.ws.transaction(write=True) as db:
            cycle = cycle_store.get(db, self.f.pid, self.f.id)
            for field in ("strategies", "scenarios"):
                cycle["delegation"].pop(field, None)
            cycle_store.save(db, cycle)
        detail = self.f.run_once("blocked")
        self.assertEqual(detail["delegation"]["strategies"][0]["id"], "AC-002")
        self.assertEqual(detail["delegation"]["scenarios"][0]["execution_status"], "passed")
        self.assertFalse(detail["runs"][0]["report"]["eligible"])

    def test_ac005_diagnostic_is_corrected_without_resending_a_valid_sibling(self):
        def propose(user):
            if len(self.fixture.proposals) == 1:
                return [strategy("AC-004", "刷新", "新进度"), strategy("AC-005", "错误控件")]
            self.assertIn("AC-005", user["feedback"])
            self.assertIn("控件", user["feedback"])
            self.assertNotIn("错误控件", user["feedback"])
            self.assertEqual([s["id"] for s in user["strategy_items"]], ["AC-005"])
            return [strategy("AC-005")]
        self.fixture.design = propose
        # Make one genuine business objection after both cases have reached review.
        def hook(phase, user, data):
            self.fixture.hook(phase, user, data)
            if phase == "review":
                data["issues"] = ["当前业务适用范围是哪些客户？"]
        self.f.hook = hook
        self.start([READ, REGION, INVENTORY, REFRESH, QUERY])
        result = self.f.run_once("blocked")
        d = result["delegation"]
        self.assertEqual(d["questions"], ["当前业务适用范围是哪些客户？"])
        records = {s["id"]: s for s in d["strategies"]}
        self.assertEqual(records["AC-004"]["attempts"], 1)
        fixed = records["AC-005"]
        self.assertEqual((fixed["attempts"], fixed["status"]), (2, "designed"))
        self.assertEqual(fixed["action"], "点击“查询”按钮")
        self.assertEqual(fixed["history"][0]["code"], "target_mismatch")
        self.assertEqual(d["criteria"][4], QUERY)
        self.assertEqual(len(self.fixture.proposals), 2)
        self.assertEqual(self.fixture.scan.call_count, 1)
        nodes = {e["activity_id"]: e["label"] for e in self.events() if e["kind"] == "activity.completed"}
        self.assertIn("纠错", nodes[fixed["activity_id"]])
        self.assertIn("推导", nodes[fixed["history"][0]["activity_id"]])

    def test_invalid_proposal_is_isolated_and_never_becomes_an_assertion_or_a_question(self):
        self.fixture.design = lambda _: [strategy("AC-005", "错误控件")]
        self.start([READ, REGION, INVENTORY, "GET /status 返回 HTTP 200。", QUERY])
        result = self.f.run_once("blocked")
        d, report = result["delegation"], result["runs"][-1]["report"]
        self.assertEqual(len(self.fixture.proposals), 2)
        self.assertEqual(d["scenarios"][4]["code"], "target_mismatch")
        self.assertEqual(d["scenarios"][4]["status"], "blocked")
        self.assertEqual(d["questions"], [])
        self.assertFalse(self.f.decision_calls)
        self.assertEqual(report["passed"], 4)
        self.assertEqual(len(report["coverage"]), 5)
        self.assertEqual(report["coverage"][-1]["status"], "unverified")
        self.assertFalse(report["eligible"])
        self.assertIn("场景依赖与隔离", report["markdown"])
        self.assertNotIn("错误控件", report["markdown"])
        self.assertFalse(result["issues"])
        with self.assertRaises(Conflict):
            self.f.action("sign", name="测试", note="覆盖不全", report_id=report["id"])

    def test_response_unknown_during_correction_preserves_checkpoint_for_explicit_retry(self):
        def propose(_):
            if len(self.fixture.proposals) == 2:
                raise provider.ModelError("transport error", unknown=True)
            return [strategy("AC-002", "错误控件")]
        self.fixture.design = propose
        self.start([READ, QUERY])
        result = self.f.run_once("blocked")
        self.assertTrue(result["delegation"]["response_unknown"])
        self.assertEqual(len(self.fixture.proposals), 2)
        self.assertFalse(result["cases"])
        self.f.action("retry")
        result = self.f.run_once("blocked")
        self.assertEqual(len(self.fixture.proposals), 3)
        self.assertEqual(self.fixture.proposals[1]["feedback"], self.fixture.proposals[2]["feedback"])
        self.assertEqual([c["basis"] for c in result["cases"]], [READ])
        self.assertEqual(self.fixture.scan.call_count, 1)

    def test_multiple_admission_errors_keep_prior_gaps_and_do_not_recompile_survivors(self):
        original = delegate_checks.compile_case
        calls = []
        def compile_case(ws, cycle, row, *args, **kwargs):
            calls.append(row["source"])
            if row["source"] in (REGION, INVENTORY):
                raise delegate_checks.NeedsInput("对应执行环境不可用。")
            return original(ws, cycle, row, *args, **kwargs)
        self.enterContext(patch.object(delegate_checks, "compile_case", side_effect=compile_case))
        self.start([READ, REGION, INVENTORY, fixture.UPLOAD])
        result = self.f.run_once("blocked")
        d = result["delegation"]
        self.assertEqual([c["basis"] for c in result["cases"]], [READ])
        self.assertEqual(calls.count(READ), 1)
        self.assertEqual(len(d["deferred_criteria"]), 3)
        self.assertEqual(len(d["deferred_questions"]), 3)
        self.assertEqual(len(result["runs"][0]["report"]["coverage"]), 4)
        self.assertFalse(d["questions"])
        self.f.visit.assert_called_once()

    def test_failure_blocks_only_descendants_and_creates_no_false_defect(self):
        def evaluate(origin, step, fetch=None):
            return ("failed", "HTTP 404") if step.path == "/delivery" else ("passed", "HTTP 200")
        self.f.visit.side_effect = evaluate
        second = "AC-001 通过后，" + REGION
        third = "AC-002 通过后，" + INVENTORY
        self.start([READ, second, third, "GET /independent 返回 HTTP 200。"])
        self.assertTrue(self.f.service.run_next())
        result = self.f.read()
        d = result["delegation"]
        run = result["runs"][0]
        self.assertEqual([s["depends_on"] for s in d["scenarios"]], [[], ["AC-001"], ["AC-002"], []])
        self.assertEqual([s["execution_status"] for s in d["scenarios"]], ["failed", "blocked", "blocked", "passed"])
        self.assertEqual({c.args[1].path for c in self.f.visit.call_args_list}, {"/delivery", "/independent"})
        self.assertEqual(len(result["issues"]), 1)
        self.assertIn("前置场景 AC-001", d["scenarios"][1]["execution_reason"])
        self.assertIn("AC-002", d["scenarios"][2]["execution_reason"])
        self.assertEqual(run["report"]["unverified"], 2)
        self.assertFalse(run["report"]["eligible"])
        self.assertEqual(len([r for r in run["results"] if not r["steps"]]), 2)
        self.assertEqual(len([r for r in self.events() if r["label"].startswith("依赖未满足")
                              and r["kind"] == "activity.blocked"]), 2)

    def test_passed_upstream_allows_its_child_with_original_evidence(self):
        second = "AC-001 通过后，" + REGION
        self.start([READ, second])
        detail = self.f.run_once("awaiting_signoff")
        self.assertTrue(detail["runs"][0]["report"]["eligible"])
        self.assertEqual([c.args[1].path for c in self.f.visit.call_args_list], ["/delivery", "/region"])
        self.assertEqual(detail["delegation"]["criteria"], [READ, second])
        self.assertEqual(detail["runs"][0]["report"]["coverage"][1]["criterion"], second)
        child = next(c["case_id"] for c in detail["cases"] if c["basis"] == second)
        detail["runs"].append(dict(case_ids=detail["runs"][0]["case_ids"], results=[]))
        self.assertIn("缺少本轮", delegate_runtime.blocked(detail, child))
        detail["runs"].pop()
        detail["delegation"]["scenarios"] = []
        self.assertEqual(delegate_http.read_source(detail["delegation"], second), second)
        self.assertFalse(cycle_quality.make_report(detail, detail["runs"][0])["eligible"])

    def test_serial_read_only_scope_orders_by_dependencies_even_when_child_was_drafted_first(self):
        second = "AC-001 通过后，" + REGION
        self.start([READ, second], allow_writes=True)
        result = self.f.run_once("awaiting_signoff")
        self.assertEqual([c["basis"] for c in result["cases"]], [second, READ])
        self.assertEqual([c.args[1].path for c in self.f.visit.call_args_list], ["/delivery", "/region"])
        self.assertTrue(result["runs"][0]["report"]["eligible"])

    def test_dependency_note_outside_criteria_prevents_call_on_unverified_parent(self):
        self.fixture.rules = [READ, REGION]
        self.f.visit.return_value = ("unverified", "本轮未取得有效响应")
        with self.f.ws.transaction(write=True) as db:
            db.execute("UPDATE designs SET requirement=? WHERE id='req'",
                       ("\n".join([READ, REGION, "AC-002 依赖 AC-001，前置失败时不执行。"]),))
        self.f.start()
        result = self.f.run_once("blocked")
        self.f.visit.assert_called_once()
        self.assertEqual(self.f.visit.call_args.args[1].path, "/delivery")
        self.assertIn("AC-001", result["delegation"]["scenarios"][1]["execution_reason"])
        self.assertFalse(result["issues"])

    def test_only_broken_generation_point_is_deferred_after_structured_retry(self):
        def broken(phase, user, data):
            self.fixture.hook(phase, user, data)
            if phase == "generation":
                data["items"][0]["number"] = 99
        self.f.hook = broken
        self.start([READ, REGION])
        detail = self.f.run_once("blocked")
        self.assertEqual(self.f.calls.count("generation"), 2)
        self.assertEqual(detail["delegation"]["scenarios"][0]["code"], "generation_format")
        self.assertFalse(detail["delegation"]["questions"])
        self.assertEqual([c["basis"] for c in detail["cases"]], [REGION])
        self.assertFalse(detail["runs"][0]["report"]["eligible"])
        self.f.visit.assert_called_once()

    def test_unauthorized_write_does_not_run_or_cancel_an_independent_get(self):
        post = 'POST /items，JSON 请求体 {"name":"a"}，返回 HTTP 201。'
        def proposal(phase, user, data):
            self.fixture.hook(phase, user, data)
            if phase == "planning":
                data["points"].append(dict(title="创建记录", source=post))
            elif phase == "generation":
                data["items"].append(dict(number=2, cases=[dict(title="创建记录", precondition="", steps=[
                    dict(action='POST /items，JSON 请求体 {"name":"a"}', expected="HTTP 201")])]))
        self.f.hook = proposal
        self.start([READ, post])
        result = self.f.run_once("blocked")
        self.assertEqual([c["basis"] for c in result["cases"]], [READ])
        self.assertIn("未授权", result["delegation"]["scenarios"][1]["reason"])
        self.assertFalse(result["delegation"]["questions"])
        self.assertFalse(result["runs"][0]["report"]["eligible"])
        self.f.visit.assert_called_once()
        self.assertEqual(self.f.visit.call_args.args[1].method, "GET")
