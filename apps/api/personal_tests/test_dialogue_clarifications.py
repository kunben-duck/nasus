"""Replay a pre-execution stop with two rounds of title corrections, preserving the original evidence."""
from copy import deepcopy
import unittest
from unittest.mock import patch

from apps.api.app.personal import (controller_plan, cycle_execution, cycle_store, delegate_acceptance, delegate_coverage,
                                   delegate_dialogue, delegate_scope, delegate_store, delegate_strategy,
                                   dialogue_titles, provider)
from apps.api.personal_tests import test_delegate_acceptance, test_delegate_flow, test_p18_grant
from apps.api.personal_tests.test_p19_dialogue import BRIEF, FIRST, SECOND, cycle

BASELINE = "首次提问前会话无标题（空标题）"
IMMEDIATE = "收到回复后标题立即自动更新，无需刷新或重开"
TOPIC = "标题从首次提问内容中提取主题词生成，不保证包含原词"
SHARED = "标题从首次提问内容提取主题词即可，不要求包含原词"
PLAIN = "普通对话标题从首次提问内容提取主题词即可，不要求包含“法国”"
AGENT = "知识问答标题从首次提问内容提取主题词即可，不要求包含“行星”"
ANSWERS = ["\n".join((BASELINE, IMMEDIATE, TOPIC)), "\n".join((SHARED, PLAIN, AGENT))]
OLD_SUMMARY = ("前置为首次提问前会话标题为空；{}发送“{}”，系统回复包含“{}”，"
               "并在收到回复后无需刷新或重开会话即可观察到会话标题由空变为从该首次提问内容提取主题词生成的标题"
               "（不要求包含“{}”）。")


def snapshot(db, f):
    """Persist the old three AC stop, using the same user evidence and two rejected drafts per AC."""
    old = cycle_store.get(db, f.pid, f.id)
    d = old["delegation"]
    answers = list(ANSWERS)
    turns, decisions = [], []
    for i, answer in enumerate(answers, 1):
        questions = ["标题基准？", "更新时间？", "标题内容？"] if i == 1 else ["主题依据？", "普通对话标题？", "知识问答标题？"]
        turns.append(dict(stage="analysis", questions=questions, answer=answer))
        for q, text in zip(questions, answer.splitlines(), strict=True):
            decisions.append(dict(id=f"Q-{len(decisions)+1:03}", source="user", status="resolved",
                                  round=i, stage="analysis", criteria=[], question=q, answer=text))
    full = "\n".join([d["requirement"], *answers])
    proposed = [
        dict(statement=OLD_SUMMARY.format("在普通对话中", "法国的首都是哪座城市？请只回答中文城市名", "巴黎", "法国"),
             evidence=["场景一：普通对话\n" + FIRST, BASELINE, IMMEDIATE, TOPIC, PLAIN]),
        dict(statement=OLD_SUMMARY.format("点击“Agent”按钮并点击“知识问答”后",
                                         "太阳系中最大的行星是哪一颗？请只回答中文名称", "木星", "行星"),
             evidence=["场景二：知识问答\n" + SECOND, BASELINE, IMMEDIATE, TOPIC, AGENT]),
    ]
    cards, _ = delegate_acceptance.prepare(full, proposed, answers, retry=True)
    rules, cards = delegate_acceptance.finalize(full, answers, cards, [])
    assert len(rules) == 3 and rules[-1] == SHARED
    assert [len(card["evidence"]) for card in cards] == [5, 5, 1]
    assert [card["status"] for card in cards] == ["verified", "verified", "fallback"]
    fault = dict(reason="第 1 步预期未能在需求依据中定位。", code="expected_evidence", suggestion="逐字摘录原文。")
    scenarios = [dict(id=card["id"], rule=r, status="blocked", access="write", depends_on=[], **fault)
                 for card, r in zip(cards, rules)]
    strategies = [dict(id=c["id"], source="model", status="unsupported", attempts=2, history=[], **fault)
                  for c in cards]
    d.update(answers=answers, decisions=decisions, clarifications=turns, clarification_rounds=2,
             criteria=rules, acceptance=cards, scenarios=scenarios, strategies=strategies, p7=True, stage="planning")
    old["_work"].update(context=delegate_scope.context(db, f.pid, full, False), design_stop="3 项受限")
    delegate_store.block(db, old, "执行能力受限，当前没有可独立执行的场景。共 3 项受限。")
    return proposed


def start(test, url):
    f = test_delegate_flow.DelegationTests()
    test.addCleanup(f.doCleanups)
    f.setUp()
    with f.ws.transaction(write=True) as db:
        db.execute("UPDATE designs SET requirement=? WHERE id='req'", (BRIEF,))
    f.start(url=url, allow_writes=True, prepare_sessions=True)
    with f.ws.transaction(write=True) as db:
        snapshot(db, f)
    report = f.read()["preparation_report"]
    test.assertEqual(report["direct"], 3)
    test.assertEqual(report["markdown"].count("expected\\_evidence"), 3)
    f.action("retry")
    return f


class ClarifiedDesign(unittest.TestCase):
    def test_reviewed_heading_survives_retry_without_reanalysis(self):
        # A free-form introduction bypasses the dedicated dialogue parser.
        # Restore the exact reviewed quotes without repeating paid planning.
        review = test_delegate_acceptance.AcceptanceCycleTests()
        self.addCleanup(review.doCleanups)
        review.setUp()
        f = review.f
        review.brief("需求：" + BRIEF)
        f.start(allow_writes=True, prepare_sessions=True)
        with f.ws.transaction(write=True) as db:
            review.criteria = snapshot(db, f)
        for card in review.criteria:
            card["evidence"].insert(-1, SHARED)
        f.action("retry")
        with patch("apps.api.app.personal.delegate_preflight.inspect", return_value=[]), \
                patch.object(provider, "post_chat", side_effect=review.reply) as transport, \
                patch.object(cycle_execution, "execute") as execute:
            self.assertTrue(f.service.run_next())
        self.assertEqual(execute.call_count, 1, f.read()["delegation"]["issue"])
        current = execute.call_args.args[1]
        d = current["delegation"]
        self.assertFalse(d.get("dialogue_contract"))
        self.assertEqual(f.calls, ["review"])
        instruction = transport.call_args.args[2]["messages"][0]["content"]
        self.assertIn("不要同时要求新旧两种结果", instruction)
        self.assertNotIn("各条用例已获授权", instruction)
        self.assertFalse(review.semantic)
        self.assertTrue(delegate_acceptance.valid(d))
        self.assertEqual([(s["source"], s["attempts"]) for s in d["strategies"]], [("local", 3)] * 2)
        for case, card in zip(current["cases"], review.criteria, strict=True):
            self.assertEqual(case["basis"], "\n".join(card["evidence"]))
            self.assertEqual(case["environment"]["initial_title"], "")
            self.assertEqual(sum(s["action"] == "send" for s in case["steps"]), 1)
            self.assertEqual(case["steps"][-1]["action"], "expect_topic")

    def test_literal_recovery_requires_the_mode_and_the_actual_action_to_agree(self):
        brief = "\n".join([BRIEF, *ANSWERS])
        for name, instruction, amendment, other in (
                ("场景一：普通对话", FIRST, PLAIN, "场景一：知识问答"),
                ("场景二：知识问答", SECOND, AGENT, "场景二：普通对话")):
            rule = "\n".join([name, instruction, ANSWERS[0], SHARED, amendment])
            with self.subTest(name=name):
                def recover(label, allowed=True):
                    return delegate_strategy.recover_literal(
                        rule.replace(name, label), brief.replace(name, label), "AC-001",
                        "expected_evidence", allow_writes=allowed)

                self.assertTrue(recover(name))
                self.assertFalse(recover(name, False))
                self.assertFalse(recover(other))
                self.assertFalse(recover("场景一：禁止发送"))

    def test_new_session_grant_rebuilds_the_same_two_turns_from_the_stopped_cycle(self):
        self._grant_session(BRIEF)

    def test_new_session_grant_after_general_planning_uses_the_same_bound_assertions(self):
        self._grant_session("需求：" + BRIEF)

    def _grant_session(self, brief):
        grant = test_p18_grant.GrantFlow()
        self.addCleanup(grant.doCleanups)
        grant.setUp()
        f = grant.f
        with f.ws.transaction(write=True) as db:
            db.execute("UPDATE designs SET requirement=? WHERE id='req'", (brief,))
        f.start(allow_writes=True, prepare_sessions=False)
        with f.ws.transaction(write=True) as db:
            snapshot(db, f)
        old = f.read()
        self.assertTrue(old["can_grant_writes"])
        grant.authorize(old)
        with patch.object(cycle_execution, "execute") as execute:
            self.assertTrue(f.service.run_next())
        self.assertEqual(execute.call_count, 1, f.read()["delegation"]["issue"])
        current = execute.call_args.args[1]
        self.assertEqual(current["runs"][-1]["id"], old["runs"][-1]["id"])
        self.assertEqual(current["delegation"]["answers"], ANSWERS)
        self.assertEqual([row["steps"][-1]["action"] for row in current["cases"]], ["expect_topic"] * 2)
        self.assertEqual([len(c["assertions"]) for c in current["delegation"]["acceptance"]], [3, 3])
        self.assertEqual(f.calls, ["review"])

    def test_already_answered_objection_cannot_freeze_an_actionless_third_criterion(self):
        review = test_delegate_acceptance.AcceptanceCycleTests()
        self.addCleanup(review.doCleanups)
        review.setUp()
        f = review.f
        review.brief("需求：" + BRIEF)
        f.start(allow_writes=True, prepare_sessions=True)
        with f.ws.transaction(write=True) as db:
            review.criteria = snapshot(db, f)
            # Recreate a worker finishing the last round of clarification.
            cycle = cycle_store.get(db, f.pid, f.id)
            delegate_store._reset(cycle["delegation"])
            cycle.update(status="queued", _work={})
            controller_plan.reset(cycle, "核对新增业务决策")
            cycle_store.save(db, cycle)
        review.extra.update(questions=["普通对话标题？"])
        with patch.object(cycle_execution, "execute") as execute:
            self.assertTrue(f.service.run_next())
        self.assertEqual(execute.call_count, 1, f.read()["delegation"]["issue"])
        d = execute.call_args.args[1]["delegation"]
        self.assertEqual(f.calls, ["analysis", "review"])
        self.assertFalse(f.decision_calls)
        self.assertEqual(d["answers"], ANSWERS)
        self.assertFalse(d["questions"])
        self.assertEqual([len(c["assertions"]) for c in d["acceptance"]], [3, 3])
        self.assertIn("按断言组装用例", [a["action"] for a in d["agent_actions"]])

    def test_submitting_the_last_answers_rechecks_shared_rules_without_a_manual_retry(self):
        f = test_delegate_flow.DelegationTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        with f.ws.transaction(write=True) as db:
            db.execute("UPDATE designs SET requirement=? WHERE id='req'", (BRIEF,))
        f.start(allow_writes=True, prepare_sessions=True)
        with f.ws.transaction(write=True) as db:
            old = cycle_store.get(db, f.pid, f.id)
            d = old["delegation"]
            first = ANSWERS[0]
            cards, _ = delegate_acceptance.prepare(BRIEF + "\n" + first, [FIRST, SECOND], [first], retry=True)
            d.update(answers=[first], clarification_rounds=1, p7=True, criteria=[FIRST, SECOND],
                     acceptance=cards, clarifications=[dict(stage="analysis", questions=["首问标题规则？"], answer=first)])
            questions = ["AC-001、AC-002 如何判断主题？", "AC-001 标题是否含指定词？", "AC-002 标题是否含指定词？"]
            delegate_store.block(db, old, "等待补充", questions=questions)
        pending = f.read()["delegation"]["pending_decisions"]
        f.action("clarify", replies=[dict(id=item["id"], answer=text)
                                    for item, text in zip(pending, ANSWERS[1].splitlines(), strict=True)])
        with f.ws.transaction() as db:
            self.assertIn("incremental", cycle_store.get(db, f.pid, f.id)["_work"])
        with patch.object(cycle_execution, "execute") as execute:
            self.assertTrue(f.service.run_next())
        self.assertEqual(execute.call_count, 1, f.read()["delegation"]["issue"])
        self.assertEqual(f.calls, ["review"])
        d = f.read()["delegation"]
        self.assertEqual(d["answers"], ANSWERS)
        self.assertEqual(len(d["criteria"]), 2)
        self.assertTrue(all(SHARED in rule for rule in d["criteria"]))

    def test_same_cycle_rebinds_both_replies_and_never_sends_a_third_query(self):
        f = start(self, "http://127.0.0.1:8181/chat")
        with patch.object(cycle_execution, "execute") as execute:
            self.assertTrue(f.service.run_next())
        d = f.read()["delegation"]
        self.assertEqual(execute.call_count, 1, d["issue"])
        current = execute.call_args.args[1]
        self.assertEqual(f.calls, ["review"])
        self.assertEqual(d["answers"], ANSWERS)
        self.assertEqual(d["clarification_rounds"], 2)
        self.assertFalse(d["questions"])
        self.assertTrue(delegate_acceptance.valid(d))
        self.assertEqual(len(current["cases"]), 2)
        self.assertEqual(d["criteria"], delegate_coverage.checklist(
            "\n".join([BRIEF, *ANSWERS]), d["criteria"], answers=ANSWERS))
        for row, card, note, other in zip(current["cases"], d["acceptance"], (PLAIN, AGENT), (AGENT, PLAIN)):
            self.assertIn(note, row["basis"])
            self.assertNotIn(other, row["basis"])
            self.assertIn(SHARED, row["basis"])
            self.assertEqual({s["source"] for s in card["evidence"]}, {"需求原文", "第 1 次补充", "第 2 次补充"})
            self.assertEqual(row["environment"]["initial_title"], "")
            ops = [s["action"] for s in row["steps"]]
            self.assertEqual(ops.count("send"), 1)
            self.assertEqual(ops[-3:], ["expect_reply", "expect_changed", "expect_topic"])
            self.assertNotIn("expect_text", ops)
        self.assertFalse(f.read()["preparation_report"]["current"])
        damaged = deepcopy(d)
        damaged["answers"][1] = SHARED
        self.assertFalse(delegate_acceptance.valid(damaged))

    def test_ambiguous_amendments_do_not_remove_original_obligations(self):
        for suffix in (SHARED, PLAIN, PLAIN + "\n" + AGENT.replace("行星", "法国"),
                       PLAIN + "\n" + AGENT.replace("不要求", "不保证"),
                       PLAIN + "\n" + AGENT + "\n禁止发送消息", PLAIN + "\n" + AGENT + "\n标题必须包含“法国”"):
            c = cycle(BRIEF)
            c["delegation"].update(answers=[ANSWERS[0], suffix])
            with self.subTest(suffix=suffix):
                self.assertFalse(delegate_dialogue.contract(c))
        c = cycle(BRIEF)
        c["delegation"].update(answers=ANSWERS, decisions=[dict(status="excluded")])
        self.assertFalse(delegate_dialogue.contract(c))

    def test_multiline_decisions_and_exact_original_evidence_can_be_reused(self):
        c = cycle(BRIEF)
        decisions = [dict(status="resolved", source="user", answer=text) for text in ANSWERS]
        decisions.append(dict(status="resolved", source="requirement", answer=FIRST))
        c["delegation"].update(answers=ANSWERS, decisions=decisions)
        self.assertEqual(len(delegate_dialogue.contract(c)), 2)
        decisions[0]["answer"] = "要求包含“法国”"
        self.assertFalse(delegate_dialogue.contract(c))

    def test_duplicate_evidence_does_not_silently_replace_the_original_assertion(self):
        c = cycle(BRIEF)
        c["delegation"].update(answers=[ANSWERS[0], SHARED + "\n" + ANSWERS[1]])
        self.assertFalse(delegate_dialogue.contract(c))

    def test_question_order_does_not_change_the_title_oracle(self):
        c = cycle(BRIEF.replace("会话标题", "对话标题"))
        c["delegation"].update(answers=["\n".join([TOPIC, IMMEDIATE, BASELINE]), ANSWERS[1]])
        rows = delegate_dialogue.contract(c)
        self.assertEqual(len(rows), 2)
        for row in rows:
            self.assertIn(c["delegation"]["answers"][0], row["source"])

    def test_common_qualifiers_or_the_full_query_are_not_a_topic(self):
        query = '法国的首都是哪座城市？请只回答中文城市名'
        for title in (query, '中文城市名', '请只回答', '哪里', '通用问答'):
            self.assertFalse(dialogue_titles.topic_match(query, title))
        self.assertTrue(dialogue_titles.topic_match(query, '首都查询'))
        self.assertTrue(dialogue_titles.topic_match('太阳系中最大的行星是哪一颗？请只回答中文名称', '太阳系之最'))
        self.assertFalse(dialogue_titles.topic_match('What is the capital of France?', 'What is the weather?'))
