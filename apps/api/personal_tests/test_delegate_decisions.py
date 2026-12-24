"""P13 through the actual cycle dispatcher, SQLite, checkpoints and model protocol."""
import json
import unittest
from unittest.mock import patch

from apps.api.app.personal import (cycle_events, cycle_quality, cycle_store, delegate_decisions as ledger,
                                    provider)
from apps.api.app.personal.storage import Conflict, new_id
from apps.api.personal_tests import test_delegate_flow as fixture

FIRST = "GET /region 返回 HTTP 200，available = true。"
SECOND = fixture.SOURCE
QUESTIONS = ["配送查询采用哪类客户？", "本轮是否验收隐藏能力？"]


class BusinessDecisions(unittest.TestCase):
    def setUp(self):
        self.f = f = fixture.DelegationTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        f.hook = self.hook
        f.review_decisions = self.review
        self.asks = QUESTIONS
        self.inputs = {}

    def hook(self, phase, user, result):
        self.inputs.setdefault(phase, []).append(user)
        if phase == "analysis":
            result.update(questions=self.asks)

    def review(self, user, data):
        for row in data["reviews"]:
            row.update(criteria=["AC-001"], options=["企业客户", "个人客户"], recommendation="企业客户")

    def start(self):
        self.f.start()
        return self.f.run_once("blocked")["delegation"]

    def submit(self, *answers):
        pending = self.f.read()["delegation"]["pending_decisions"]
        replies = [dict(id=p["id"], answer=a) for p, a in zip(pending, answers, strict=True)]
        self.f.action("clarify", replies=replies[::-1])

    def test_reversed_replies_keep_identity_across_nodes_and_report(self):
        d = self.start()
        self.assertEqual(d["pending_decisions"][0]["options"], ["企业客户", "个人客户"])
        self.submit("企业客户", "明确排除")
        end = self.f.run_once("awaiting_signoff")
        d = end["delegation"]
        self.assertEqual(d["answers"], ["企业客户\n明确排除"])
        self.assertEqual([row["status"] for row in d["decisions"]], ["resolved", "excluded"])
        self.assertEqual([r["question"] for r in d["clarifications"][0]["replies"]], QUESTIONS)
        self.assertEqual(len(self.f.decision_calls), 1)
        self.assertEqual(self.inputs["analysis"][-1]["targeted_analysis"]["affected"], ["AC-001"])
        for phase in ("analysis", "planning", "generation", "review"):
            memory = self.inputs[phase][-1]["decision_memory"]
            self.assertEqual([r["answer"] for r in memory], ["企业客户", "明确排除"])
        self.assertEqual(d["decisions"][0]["reused_count"], 1)
        self.assertIn("业务决策", end["runs"][0]["report"]["markdown"])
        self.assertFalse(end["signature"])
        self.assertEqual(self.f.visit.call_count, 1)
        self.assertEqual(self.start()["decisions"], [])  # Never transfer to a sibling cycle.

    def test_answer_set_atomicity_revision_and_replay(self):
        d = self.start()
        p, q = d["pending_decisions"]
        r = dict(id=p["id"], answer="企业客户")
        s = dict(id=q["id"], answer="明确排除")
        for rows in ([r], [r, r], [r, dict(s, id="Q-999")], [r, dict(s, answer=" ")]):
            with self.subTest(rows=rows), self.assertRaises(Conflict):
                self.f.action("clarify", replies=rows)
        self.assertFalse(self.f.read()["delegation"]["answers"])
        with self.assertRaises(Conflict):
            self.f.action("clarify", replies=[r, s], note="覆盖回答")
        with self.assertRaises(Conflict):
            self.f.action("retry", replies=[r, s])
        cmd = cycle_store.Action(revision=self.f.read()["revision"], action="clarify", replies=[r, s])
        key = new_id()
        for _ in range(2):
            self.f.service.dispatch(self.f.pid, cmd, key, self.f.id)
        with self.assertRaises(Conflict):
            self.f.service.dispatch(self.f.pid, cmd, new_id(), self.f.id)
        self.assertEqual(len(self.f.read()["delegation"]["answers"]), 1)
        self.f.visit.assert_not_called()

    def test_old_numbered_answers_migrate_without_assigning_ambiguous_prose(self):
        questions = [f"场景{i} 的规则？" for i in range(1, 6)]
        text = "1. 前三问总结成功 2. 保留已有会话 3. 不大于50 4. 明确隐藏能力排除 5. 明确排除"
        d = dict(stage="analysis", answers=[text, "一个统答"],
                 clarifications=[dict(stage="analysis", questions=questions, answer=answer)
                                 for answer in (text, "一个统答")])
        self.assertEqual([m["answer"] for m in ledger.active(d)],
                         ["前三问总结成功", "保留已有会话", "不大于50", "明确隐藏能力排除", "明确排除"])
        self.assertEqual(d["decisions"][-1]["status"], "excluded")
        self.assertEqual(ledger._split(questions, "1. 甲 3. 乙 3. 丙 4. 丁 5. 戊"), [])

    def test_upgrade_allows_one_explicit_recheck_of_legacy_answers(self):
        self.f.start()
        with self.f.ws.transaction(write=True) as db:
            old = cycle_store.get(db, self.f.pid, self.f.id)
            d = old["delegation"]
            d.pop("decisions")
            d.pop("clarification_rounds")
            reply = "1. 企业客户 2. 明确排除"
            d.update(questions=QUESTIONS, answers=[reply],
                     clarifications=[dict(stage="analysis", questions=QUESTIONS, answer=reply)])
            old.update(status="blocked", _active=False)
            cycle_store.save(db, old)
        self.assertTrue(self.f.read()["delegation"]["can_recheck"])
        self.assertEqual(self.f.calls, [])
        self.f.action("continue_design")
        self.f.run_once("awaiting_signoff")
        self.assertEqual(self.f.decision_calls, [])
        self.assertEqual([r["answer"] for r in self.inputs["analysis"][0]["decision_memory"]],
                         ["企业客户", "明确排除"])

    def test_unknown_reviewer_response_requires_explicit_retry_of_only_the_review(self):
        def unknown(user, data):
            raise provider.ModelError("响应中断", unknown=True)
        self.f.review_decisions = unknown
        d = self.start()
        self.assertTrue(d["response_unknown"])
        self.assertFalse(d["questions"])
        self.assertEqual(len(self.f.decision_calls), 1)
        self.f.review_decisions = self.review
        self.f.action("retry")
        d = self.f.run_once("blocked")["delegation"]
        self.assertEqual(len(self.f.decision_calls), 2)
        self.assertEqual(self.f.calls, ["analysis"])
        self.assertEqual(d["questions"], QUESTIONS)

    def test_only_unresolved_question_survives_a_changed_wording(self):
        self.asks = QUESTIONS[:1]
        self.start()
        self.submit("企业客户")
        self.asks = ["配送查询的客户类型是什么？", "是否使用新价格？"]
        def rephrase(user, data):
            data["reviews"][0].update(verdict="history", memory_id=user["decision_memory"][0]["id"])
        self.f.review_decisions = rephrase
        d = self.f.run_once("blocked")["delegation"]
        self.assertEqual(d["questions"], self.asks[1:])
        self.assertEqual(d["decisions"][-1]["source"], "history")
        self.assertEqual(d["decisions"][-1]["answer"], "企业客户")
        self.f.visit.assert_not_called()

    def test_incremental_recheck_keeps_other_card_and_resolves_only_one_item(self):
        with self.f.ws.transaction(write=True) as db:
            db.execute("UPDATE designs SET requirement=? WHERE id='req'", (FIRST + "\n" + SECOND,))
        semantic = []

        def ask(phase, user, data):
            if phase == "analysis":
                rules = [SECOND] if "targeted_analysis" in user else [FIRST, SECOND]
                data.update(criteria=[dict(statement=q, evidence=[q]) for q in rules],
                            questions=[] if semantic else ["地区是否可配送？"])

        def transport(url, key, body, on_delta=None):
            user = json.loads(body["messages"][1]["content"])
            if "conditions" not in user:
                return self.f.reply(url, key, body, on_delta)
            semantic.append(user)
            rows = [dict(id=item["id"], verdict="supported", reason="结果明确") for item in user["conditions"]]
            if len(semantic) == 1:
                rows[1].update(verdict="missing", reason=QUESTIONS[0])
            result = dict(reviews=rows, resolved_questions=[1] if len(semantic) == 1 else [])
            text = json.dumps(result, ensure_ascii=False)
            on_delta(text)
            return dict(choices=[dict(message=dict(role="assistant", content=text), finish_reason="stop")])

        self.enterContext(patch.object(provider, "post_chat", side_effect=transport))
        self.f.hook = ask
        self.f.review_decisions = lambda user, data: None
        d = self.start()
        self.assertEqual(len(d["questions"]), 1)
        self.assertIn("AC-002", d["questions"][0])
        self.submit("企业客户")
        end = self.f.run_once("awaiting_signoff")
        self.assertEqual([r["id"] for r in semantic[-1]["conditions"]], ["AC-002"])
        self.assertEqual(semantic[-1]["decision_memory"][0]["answer"], "企业客户")
        self.assertEqual(semantic[-1]["clarifications"][-1]["questions"], d["questions"])
        self.assertEqual(d["acceptance"][0], end["delegation"]["acceptance"][0])
        self.assertEqual(len(end["cases"]), 2)
        with self.f.ws.transaction() as db:
            events = cycle_events.events(db, self.f.id)
        for label in ("独立澄清复核", "增量需求分析"):
            self.assertTrue(any(e["label"] == label and e["kind"] == "progress" for e in events))

    def test_two_round_cap_executes_only_independent_read_and_prevents_signoff(self):
        with self.f.ws.transaction(write=True) as db:
            db.execute("UPDATE designs SET requirement=? WHERE id='req'", (FIRST + "\n" + SECOND,))

        def ask(phase, user, data):
            if phase == "analysis":
                data.update(criteria=[FIRST] if "targeted_analysis" in user else [FIRST, SECOND],
                            questions=["地区客户规则存在冲突，应采用哪一种？"])
        self.f.hook = ask
        self.start()
        self.submit("待确认")
        self.f.run_once("blocked")
        self.submit("不确定")
        end = self.f.run_once("blocked")
        d = end["delegation"]
        self.assertTrue(d["deferred_questions"])
        self.assertEqual(d["criteria"], [SECOND])
        self.assertEqual(d["deferred_criteria"][0]["rule"], FIRST)
        self.assertEqual([c["basis"] for c in end["cases"]], [SECOND])
        report = end["runs"][-1]["report"]
        self.assertIn("覆盖缺口", report["markdown"])
        self.assertEqual(report["coverage"][0]["status"], "passed")
        self.assertFalse(cycle_quality.make_report(end, end["runs"][-1])["eligible"])
        with self.assertRaises(Conflict):
            self.f.action("sign", name="用户", note="已确认", report_id=report["id"])

    def test_two_round_cap_does_not_execute_ambiguous_or_write_scope(self):
        self.asks = ["业务场景是否存在冲突？"]
        self.f.start(allow_writes=True)
        self.f.run_once("blocked")
        for answer in ("待定", "不清楚"):
            self.submit(answer)
            d = self.f.run_once("blocked")["delegation"]
        self.assertTrue(d["deferred_questions"])
        self.assertTrue(d["pending_decisions"])
        self.f.visit.assert_not_called()
