"""One explicit new conversation, a verbatim question and a non-empty assistant reply."""
from copy import deepcopy
import unittest
from unittest.mock import patch

from apps.api.app.personal import (cycle_business, cycle_execution, cycle_intent, cycle_schedule,
                                   cycle_ui, cycle_ui_runner, delegate_acceptance, delegate_assertions, delegate_coverage,
                                   delegate_dialogue, delegate_environment)
from apps.api.app.personal.storage import Conflict
from apps.api.personal_tests import test_delegate_flow, test_p18_grant, test_p19_dialogue


QUESTION = "你好，请用一句话介绍春天"
ACTION = f"新建一个会话，发送“{QUESTION}”"
EXPECTED = "等待本次提问收到一条非空的助手回复"
BRIEF = ACTION + "，" + EXPECTED + "。"


class SimpleContract(unittest.TestCase):
    def test_reply_phrasings_preserve_the_source_and_never_require_a_title(self):
        for action, expected in ((ACTION, EXPECTED), (ACTION, "助手回复非空"),
                                 (ACTION, "本轮助手的回复非空"),
                                 (ACTION, "本轮提问收到一条非空助手回复"),
                                 (ACTION, "等待收到一条非空的回复"), (ACTION, "回复不为空"),
                                 (ACTION.replace("新建一个会话，", "新建对话后"), "收到非空的模型回复"),
                                 (ACTION.replace("新建一个会话，", "创建一个新会话并"), "助手回复内容不为空")):
            with self.subTest(action=action, expected=expected):
                brief = action + "，" + expected + "。"
                row, = delegate_dialogue.contract(test_p19_dialogue.cycle(brief))
                self.assertEqual(row["source"], brief)
                self.assertEqual(row["content"]["steps"], [dict(action=action, expected=expected)])
                steps = cycle_intent.plan(row["content"], "/app/#/home")
                self.assertEqual([s["action"] for s in steps], ["open", "send", "expect_reply"])
                self.assertEqual([s["value"] for s in steps], ["", QUESTION, ""])
                cycle_ui.check_coverage(steps, row["content"], "/app/#/home")
                self.assertEqual(delegate_coverage.checklist(brief, []), [brief])

    def test_wrapped_action_and_result_stay_bound_to_one_turn(self):
        brief = ACTION + "。\n" + EXPECTED + "。"
        row, = delegate_dialogue.contract(test_p19_dialogue.cycle(brief))
        self.assertEqual(row["content"]["steps"], [dict(action=ACTION, expected=EXPECTED)])
        self.assertTrue(cycle_business.requires_fresh(row["source"]))

    def test_forbidden_extra_or_ambiguous_obligations_do_not_become_a_single_send(self):
        for text in ("禁止" + BRIEF, "示例：" + BRIEF, "禁止新建会话。\n" + BRIEF, BRIEF + "\n" + BRIEF,
                     BRIEF.replace("一条", "两条"), BRIEF.replace("助手回复", "用户消息"),
                     BRIEF.replace("收到", "没有收到"), BRIEF.replace("新建一个", "在已有"),
                     BRIEF.replace(EXPECTED, "助手回复包含“”"), BRIEF + "同时检查回答相关性。",
                     BRIEF + "请验证会话标题。", "初始标题为“新对话”。\n" + BRIEF):
            with self.subTest(text=text):
                self.assertFalse(delegate_dialogue.contract(test_p19_dialogue.cycle(text)))
        with self.assertRaises(ValueError):
            cycle_intent.plan(dict(steps=[dict(action=ACTION, expected=EXPECTED)] * 2), "/")

    def test_reply_and_session_cannot_be_silently_weakened(self):
        row, = delegate_dialogue.contract(test_p19_dialogue.cycle(BRIEF))
        weaker = deepcopy(row)
        weaker["content"]["steps"][0]["action"] = f"发送“{QUESTION}”"
        self.assertEqual(delegate_coverage.links([BRIEF], [weaker]), [[]])
        required = BRIEF.replace(EXPECTED, "助手回复包含“春天”")
        row, = delegate_dialogue.contract(test_p19_dialogue.cycle(required))
        steps = cycle_intent.plan(row["content"], "/")
        self.assertEqual(steps[-1]["value"], "春天")
        steps[-1]["value"] = ""
        with self.assertRaises(ValueError):
            cycle_ui.check_coverage(steps, row["content"], "/")

    def start(self, **options):
        flow = test_delegate_flow.DelegationTests()
        self.addCleanup(flow.doCleanups)
        flow.setUp()
        with flow.ws.transaction(write=True) as db:
            db.execute("UPDATE designs SET requirement=? WHERE id='req'", (BRIEF,))
        flow.start(**options)
        return flow

    def compiled(self, flow):
        with patch.object(cycle_execution, "execute") as execute:
            self.assertTrue(flow.service.run_next())
            self.assertEqual(execute.call_count, 1, flow.read()["delegation"])
        self.assertEqual(flow.calls, ["review"])
        cycle = execute.call_args.args[1]
        d = cycle["delegation"]
        self.assertTrue(delegate_acceptance.valid(d))
        self.assertEqual(d["criteria"], [BRIEF])
        self.assertEqual(d["questions"], [])
        card, = d["acceptance"]
        assertion, = card["assertions"]
        self.assertEqual((assertion["type"], assertion["value"], assertion["evidence"]), ("expect_reply", "", [1]))
        case, = cycle["cases"]
        self.assertTrue(delegate_assertions.matches(d, BRIEF, case["steps"]))
        self.assertEqual(case["plan_source"], "local")
        self.assertEqual(case["environment"], dict(instance="AC-001", mode="fresh"))
        self.assertEqual(cycle_schedule.instance(cycle, case), "AC-001")
        self.assertEqual([s["action"] for s in case["steps"]], ["open", "send", "expect_reply"])
        return cycle

    def test_authorized_single_turn_goes_directly_to_review_and_plan(self):
        cycle = self.compiled(self.start(allow_writes=True, prepare_sessions=True))
        case, = cycle["cases"]
        no_sessions = dict(cycle, prepare_sessions=False)
        dispatched = dict(case, entry_path=cycle["entry_path"])
        cycle_ui_runner._validate_case(cycle["origin"], dispatched, True)
        with self.assertRaises(Conflict):
            cycle_ui_runner._validate_case(cycle["origin"], dict(dispatched, environment=None), True)
        with self.assertRaises(Conflict):
            delegate_environment.expected(no_sessions, case)
        with self.assertRaises(Conflict):
            cycle_schedule.instance(no_sessions, dict(case, environment=None))
        with self.assertRaises(Conflict):
            cycle_schedule.instance(cycle, dict(case, environment=dict(instance="AC-001", mode="continue")))

    def test_write_alone_never_reuses_current_conversation_and_grant_resumes_same_cycle(self):
        for writes in (False, True):
            with self.subTest(writes=writes):
                flow = self.start(allow_writes=writes)
                stopped = flow.run_once("blocked")
                self.assertTrue(stopped["can_grant_writes"])
                self.assertFalse(flow.calls or stopped["cases"])
                scene, = stopped["delegation"]["scenarios"]
                self.assertEqual(scene["code"], "shared_target" if writes else "write_denied")
                scope = test_p18_grant.GrantFlow().scope(stopped)
                flow.action("grant_writes", write_scope=scope)
                final = self.compiled(flow)
                self.assertEqual(final["runs"][0]["id"], stopped["runs"][0]["id"])
                self.assertEqual(final["id"], stopped["id"])
