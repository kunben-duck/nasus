"""P14 with real checkpoints, coverage, task graph, UI compilation and release gates."""
import json
import unittest
from unittest.mock import patch

from apps.api.app.personal import batch_report, cycle_events, cycle_store, delegate_store, provider
from apps.api.personal_tests import test_delegate_flow

READ = "GET /delivery 返回 HTTP 200，available = true。"
QUERY = "查询后页面显示“已就绪”。"
UPLOAD = "已有会话仅上传“预算.v2.xlsx”后，原会话标题保持不变。"
OLD = "第 15 条验收条件缺少可执行步骤，请明确操作与预期。"


class StrategyFlow(unittest.TestCase):
    def setUp(self):
        self.f = f = test_delegate_flow.DelegationTests()
        self.scan = self.enterContext(patch("apps.api.app.personal.delegate_preflight.inspect", return_value=[]))
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.rules = [READ, UPLOAD]
        self.asks = []
        self.proposals = []
        self.verdict = "unsupported"
        self.explanation = "浏览器无法上传文件。"
        f.hook = self.hook
        self.enterContext(patch.object(provider, "post_chat", side_effect=self.transport))

    def hook(self, phase, user, result):
        if phase == "analysis":
            result.update(criteria=self.rules, questions=[])
        if phase == "planning":
            result.update(questions=self.asks)

    def transport(self, url, key, body, on_delta=None):
        user = json.loads(body["messages"][1]["content"])
        if "strategy_items" not in user:
            return self.f.reply(url, key, body, on_delta)
        self.proposals.append(user)
        result = self.design(user)
        text = json.dumps(dict(strategies=result), ensure_ascii=False)
        on_delta(text)
        return dict(choices=[dict(message=dict(role="assistant", content=text), finish_reason="stop")])

    def design(self, user):
        return [dict(id=item["id"], verdict=self.verdict, reason=self.explanation) for item in user["strategy_items"]]

    def start(self, **kwargs):
        with self.f.ws.transaction(write=True) as db:
            db.execute("UPDATE designs SET requirement=? WHERE id='req'", ("\n".join(self.rules),))
        self.f.start(**kwargs)

    def test_old_planning_gap_at_ac015_does_not_reask_or_grant_release(self):
        f = self.f
        self.rules = [READ, *(f"GET /other/{i} 返回 HTTP 200，active = true。" for i in range(13)), UPLOAD]
        self.start()
        with f.ws.transaction(write=True) as db:
            cycle = cycle_store.get(db, f.pid, f.id)
            d = cycle["delegation"]
            d.update(stage="planning", answers=[UPLOAD], clarification_rounds=1, question_sequence=11,
                     clarifications=[dict(stage="planning", questions=[OLD], answer=UPLOAD)],
                     decisions=[dict(id="Q-010", stage="planning", source="user", round=1, question=OLD,
                                     criteria=["AC-015"], answer=UPLOAD, status="resolved")],
                     pending_decisions=[dict(id="Q-011", question=OLD, criteria=["AC-015"])])
            delegate_store.block(db, cycle, "已核对之前的回答", questions=[OLD])
        self.assertTrue(f.read()["delegation"].get("can_redesign"))
        f.action("continue_design")
        result = f.run_once("blocked")
        d = result["delegation"]
        self.assertEqual(d["questions"], [])
        self.assertEqual(self.proposals[0]["strategy_items"][0]["id"], "AC-015")
        self.assertEqual(self.proposals[0]["decision_memory"][0]["answer"], UPLOAD)
        self.assertEqual(d["deferred_criteria"][0]["card"]["id"], "AC-015")
        self.assertEqual(len(result["cases"]), 14)
        self.assertFalse(result["runs"][0]["report"]["eligible"])
        self.assertEqual(len(d["answers"]), 1)
        report = result["runs"][0]["report"]
        self.assertEqual(report["coverage"][-1], dict(criterion=UPLOAD, checks=[], status="unverified"))
        aggregate = batch_report.item({}, result, "")
        self.assertEqual((aggregate["criteria_checked"], aggregate["criteria_total"]), (14, 15))
        with f.ws.transaction() as db:
            labels = [e["label"] for e in cycle_events.events(db, f.id) if e["kind"] == "activity.completed"]
        for title in ("前置浏览器探索", "自主测试设计与策略推导", "独立场景分流"):
            self.assertIn(title, labels)

    def test_unavailable_operation_does_not_become_a_question_or_authorize_writes(self):
        self.rules[1] = UPLOAD.replace(".xlsx", ".unsupported")
        self.explanation = "当前无法生成这种格式的测试文件。"
        self.start(allow_writes=True)
        result = self.f.run_once("blocked")
        self.assertFalse(result["delegation"]["questions"])
        self.assertEqual([r["basis"] for r in result["cases"]], [READ])
        self.assertEqual([step["method"] for c in result["cases"] for step in c["steps"]], ["GET"])
        self.assertEqual(result["delegation"]["deferred_criteria"][0]["rule"], self.rules[1])
        self.assertFalse(result["runs"][0]["report"]["eligible"])
        self.assertFalse(self.f.decision_calls)
        self.f.visit.assert_called_once()
        self.assertEqual(len(self.proposals), 1)

    def test_missing_business_fact_goes_to_independent_review_once(self):
        self.rules = [READ, "已有会话上传文件后，应按会话状态处理标题。"]
        self.verdict, self.explanation = "missing", "已有会话应保留标题还是更新为文件名？"
        self.start()
        detail = self.f.run_once("blocked")
        d = detail["delegation"]
        self.assertEqual(len(self.f.decision_calls), 1)
        self.assertEqual(len(d["pending_decisions"]), 1)
        self.assertEqual(d["pending_decisions"][0]["criteria"], ["AC-002"])
        self.assertIn(self.explanation, d["questions"][0])
        self.assertNotIn("步骤", d["questions"][0])
        self.f.visit.assert_not_called()

    def test_only_pure_technical_prompt_is_removed_and_does_not_recur(self):
        self.asks = ["请明确测试步骤。"]
        self.start()
        d = self.f.run_once("blocked")["delegation"]
        self.assertFalse(d["questions"])
        self.assertEqual(d["stage"], "execution")
        self.assertEqual(len(self.proposals), 1)
        self.assertEqual(self.f.decision_calls, [])
        self.assertEqual(d["strategies"][0]["status"], "unsupported")
        self.f.visit.assert_called_once()

    def test_repeated_question_after_resolution_becomes_a_gap_not_an_endless_loop(self):
        self.verdict, self.explanation = "missing", "已有会话上传文件后标题是否保持不变？"
        def answer(user, result):
            result["reviews"][0].update(verdict="requirement", answer=UPLOAD)
        self.f.review_decisions = answer
        self.start()
        d = self.f.run_once("blocked")["delegation"]
        self.assertEqual(len(self.f.decision_calls), 1)
        self.assertEqual(len(self.proposals), 2)
        self.assertEqual(self.proposals[-1]["decision_memory"][0]["answer"], UPLOAD)
        self.assertFalse(d["questions"])
        self.assertEqual(d["stage"], "execution")
        self.assertEqual(self.scan.call_count, 1)

    def test_later_batch_transport_failure_only_retries_unfinished_batch(self):
        self.rules = [READ, *(f"会话 {i} 上传文件后标题保持不变。" for i in range(6))]
        design = self.design
        def disrupted(user):
            if len(self.proposals) == 2:
                raise provider.ModelError("结果未知", unknown=True)
            return design(user)
        self.design = disrupted
        self.start()
        d = self.f.run_once("blocked")["delegation"]
        self.assertTrue(d["response_unknown"])
        self.assertEqual(len(d["strategies"]), 5)
        self.assertFalse(d["questions"])
        self.f.visit.assert_not_called()
        self.f.action("retry")
        d = self.f.run_once("blocked")["delegation"]
        self.assertEqual([len(i["strategy_items"]) for i in self.proposals], [5, 1, 1])
        self.assertEqual(d["stage"], "execution")
        self.assertEqual(len(d["deferred_criteria"]), 6)
        self.assertEqual(self.scan.call_count, 1)

    def test_no_independent_execution_when_query_depends_on_missing_branch(self):
        self.rules[1] = "根据上述查询的结果上传文件，标题保持不变。"
        self.start()
        d = self.f.run_once("blocked")["delegation"]
        self.assertEqual(d["stage"], "planning")
        self.assertEqual(d["questions"], [])
        self.assertEqual(d["strategies"][0]["status"], "unsupported")
        self.f.visit.assert_not_called()

    def test_blocked_original_in_flight_response_cannot_restart(self):
        self.start()
        with self.f.ws.transaction(write=True) as db:
            cycle = cycle_store.get(db, self.f.pid, self.f.id)
            cycle["delegation"].update(stage="planning")
            delegate_store.block(db, cycle, "结果未知", questions=[OLD], unknown=True)
        self.assertFalse(self.f.read()["delegation"].get("can_redesign"))
        self.f.visit.assert_not_called()

    def test_model_proposal_uses_preflight_but_evidence_is_the_original(self):
        rule = "用户点击“查询”按钮，页面显示“已就绪”。"
        self.rules = [READ, rule]
        self.scan.return_value = [dict(name="查询", role="button")]
        def propose(user):
            self.assertEqual(user["observations"], self.scan.return_value)
            return [dict(id="AC-002", verdict="designed", reason="核对查询结果",
                         content=dict(title="页面查询", precondition="",
                                      steps=[dict(action="点击“查询”按钮", expected="页面显示“已就绪”")]))]
        self.design = propose
        self.start()
        def review(phase, user, result):
            self.hook(phase, user, result)
            if phase == "review":
                result["issues"] = ["当前业务适用范围是哪些客户？"]
        self.f.hook = review
        detail = self.f.run_once("blocked")
        strategy, = detail["delegation"]["strategies"]
        self.assertEqual(strategy["source"], "model")
        self.assertEqual(strategy["expected"], "页面显示“已就绪”")
        self.assertEqual(detail["delegation"]["questions"], ["当前业务适用范围是哪些客户？"])
        self.assertFalse(detail["cases"])

    def test_technical_prompt_without_any_criteria_does_not_become_business_question(self):
        self.rules = ["需关注文件上传。"]
        def ask(phase, user, data):
            self.assertEqual(phase, "analysis")
            data.update(criteria=[], questions=[OLD, "请提供上传按钮的选择器。"])
        self.f.hook = ask
        self.start()
        d = self.f.run_once("blocked")["delegation"]
        self.assertFalse(d["questions"])
        self.assertFalse(self.f.decision_calls)
        self.f.visit.assert_not_called()

    def test_admission_keeps_only_equivalent_approved_request(self):
        from apps.api.app.personal import delegate_checks
        def dispatch(phase, user, data):
            self.hook(phase, user, data)
            if phase == "planning":
                data["points"].append(dict(title="第二个地区", source=self.rules[1]))
            if phase == "generation":
                data["items"].append(dict(number=2, cases=[dict(title="第二个地区", precondition="",
                    steps=[dict(action="GET /region", expected="HTTP 200，enabled = true")])]))
        self.rules = [READ, "GET /region 返回 HTTP 200，enabled = true。"]
        original = delegate_checks.compile_case
        def unavailable(ws, cycle, row, *args, **kwargs):
            if row["source"] == self.rules[1]:
                raise delegate_checks.NeedsInput("执行环境不支持。")
            return original(ws, cycle, row, *args, **kwargs)
        self.enterContext(patch.object(delegate_checks, "compile_case", side_effect=unavailable))
        self.f.hook = dispatch
        self.start()
        detail = self.f.run_once("blocked")
        self.assertEqual([r["basis"] for r in detail["cases"]], [READ])
        self.f.visit.assert_called_once()
        self.assertFalse(detail["runs"][0]["report"]["eligible"])
        self.assertFalse(detail["delegation"]["questions"])

    def test_shared_control_is_not_an_independent_scenario(self):
        from apps.api.app.personal import delegate_decisions
        opposite = "点击“查询”按钮，页面不显示“已就绪”。"
        for rules in ([QUERY, opposite], [opposite, QUERY]):
            data = dict(requirement="\n".join(rules), criteria=rules, p7=True, answers=[],
                        acceptance=[dict(id="AC-001", status="verified"), dict(id="AC-002", status="conflict")])
            cycle = dict(delegation=data, allow_writes=False, entry_path="/")
            self.assertEqual(delegate_decisions.independent_subset(cycle, [
                dict(criteria=["AC-002"], question="查询结果有冲突")], derive=True), [])
            self.assertNotIn("deferred_criteria", data)

    def test_ordinary_generated_case_cannot_drop_repeated_actions(self):
        from apps.api.app.personal import delegate_checks
        rule = "连续3次点击“查询”按钮，页面显示“已就绪”。"
        row = dict(source=rule, content=dict(title="查询结果", precondition="", steps=[
            dict(action="点击“查询”按钮", expected="页面显示“已就绪”")]))
        cycle = dict(entry_path="/", model_planning=False, allow_writes=False,
                     delegation=dict(requirement=rule, answers=[]))
        with self.assertRaises(delegate_checks.NeedsInput):
            delegate_checks.compile_case(None, cycle, row, None)
