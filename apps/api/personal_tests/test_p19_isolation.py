"""Conversation partitioning uses the same approved operations and scope as full execution."""
import unittest

from apps.api.app.personal import (cycle_business, cycle_intent, delegate_acceptance, delegate_dialogue,
                                   delegate_environment as env)
from apps.api.app.personal.storage import Conflict
from apps.api.personal_tests.test_p18_resources import isolate, prepared

DEFAULT = '发送“法国的首都是哪座城市？请只回答中文城市名”，回复包含“巴黎”，会话标题发生变化，会话标题包含“法国”。'
AGENT = '点击“Agent”按钮，点击“知识问答”，发送“太阳系中最大的行星是哪一颗？请只回答中文名称”，回复包含“木星”，会话标题发生变化，会话标题包含“行星”。'
GAP = "模拟服务超时后，页面显示重试。"
HEADER = '前置条件\n两个场景各使用一个独立的新会话，初始标题为“新对话”。每个场景只提问一次。\n'


def brief(text, *rules):
    cycle = prepared(*rules)
    cards, _ = delegate_acceptance.prepare(text, rules, [], retry=True)
    cycle["delegation"].update(requirement=text, acceptance=cards)
    return cycle


class DialoguePartition(unittest.TestCase):
    def test_independent_turns_can_share_a_line_when_each_has_a_complete_oracle(self):
        for left, right in (("场景一：", "场景二："), ("验收条件1：", "验收条件2："), ("", "")):
            with self.subTest(first=left):
                text = left + DEFAULT + right + AGENT + "\n" + GAP
                cycle = brief(text, DEFAULT, AGENT, GAP)
                self.assertEqual([r["source"] for r in isolate(cycle, "AC-003")], [DEFAULT, AGENT])
                d = cycle["delegation"]
                self.assertTrue(delegate_acceptance.valid(d))
                self.assertEqual([s["environment"]["instance"] for s in d["scenarios"][:2]], ["AC-001", "AC-002"])

    def test_never_split_off_a_precondition_an_extra_assertion_or_an_example(self):
        for line in ("只有账户已开通时，" + DEFAULT, DEFAULT + "必须同时核实第二条回复。",
                     "不可发送以下问题。" + DEFAULT, "示例：" + DEFAULT):
            with self.subTest(line=line):
                cycle = prepared(DEFAULT, GAP)
                cycle["delegation"]["requirement"] = line + "\n" + GAP
                self.assertFalse(isolate(cycle, "AC-002"))
                self.assertNotEqual(cycle["delegation"]["scenarios"][0]["status"], "ready")

    def test_bound_context_preserves_multiline_assertions_and_default_title(self):
        first = DEFAULT.replace("，回复", "。\n回复").replace("，会话标题发生变化", "。\n会话标题发生变化")
        cycle = prepared(first, AGENT, header=HEADER)
        d = cycle["delegation"]
        d.update(p6=True, dialogue_contract=True)
        self.assertEqual([r["source"] for r in delegate_dialogue.contract(cycle)], [first, AGENT])
        self.assertEqual([r["source"] for r in isolate(cycle, "AC-002")], [first])
        self.assertTrue(delegate_acceptance.valid(d))
        case = dict(auto_ui=True, basis=first, steps=cycle_intent.plan(cycle_business.plan(first, ""), "/"))
        binding = env.expected(cycle, case)
        self.assertEqual(binding, dict(mode="fresh", instance="AC-001", initial_title="新对话"))
        self.assertNotIn(binding["initial_title"], env.describe(binding))
        d["scenarios"][0]["environment"]["initial_title"] = "新会话"
        with self.assertRaises(Conflict):
            env.expected(cycle, case)

    def test_old_marker_does_not_allow_unknown_context_or_new_constraints(self):
        for change in (dict(answers=["禁用全部写入"]), dict(include_code=True), dict(answers=["补充说明"])):
            cycle = prepared(DEFAULT, AGENT, header=HEADER)
            cycle["delegation"].update(p6=True, dialogue_contract=True, **change)
            self.assertFalse(isolate(cycle, "AC-002"))
        cycle = prepared(DEFAULT, AGENT, header=HEADER + "前提：仅在账户有效时。\n")
        cycle["delegation"].update(p6=True, dialogue_contract=True)
        self.assertFalse(isolate(cycle, "AC-002"))

    def test_one_blocker_leaves_four_sessions_only_with_the_separate_grant(self):
        rules = [DEFAULT, AGENT, DEFAULT.replace("法国", "日本").replace("巴黎", "东京"),
                 DEFAULT.replace("法国", "德国").replace("巴黎", "柏林"), GAP]
        cycle = prepared(*rules)
        cycle["prepare_sessions"] = False
        self.assertFalse(isolate(cycle, "AC-005"))
        for scene in cycle["delegation"]["scenarios"][:-1]:
            self.assertEqual(scene["code"], "shared_target")
            self.assertIn("独立会话准备授权", scene["suggestion"])
            self.assertNotIn("environment", scene)
        cycle["prepare_sessions"] = True
        self.assertEqual([r["source"] for r in isolate(cycle, "AC-005")], rules[:-1])
        self.assertEqual(env.impacts(cycle["delegation"]["scenarios"])[0]["roots"], ["AC-005"])

    def test_rephrased_identical_submission_never_survives_by_changing_the_assertion(self):
        duplicate = DEFAULT.replace("发送", "提问").replace("巴黎", "里昂")
        for unavailable in (("AC-004",), ("AC-002", "AC-004")):
            cycle = prepared(DEFAULT, duplicate, AGENT, GAP)
            self.assertEqual([r["source"] for r in isolate(cycle, *unavailable)], [AGENT])
            self.assertEqual(cycle["delegation"]["scenarios"][0]["code"], "ambiguous_case")

    def test_named_dependency_blocks_descendants_but_preserves_unrelated_dialogue(self):
        text = "场景一：" + GAP + "\n根据场景一决定后续结果。\n" + AGENT
        cycle = brief(text, GAP, "根据场景一决定后续结果。", AGENT)
        self.assertEqual([r["source"] for r in isolate(cycle, "AC-001")], [AGENT])
        first, dependent, other = cycle["delegation"]["scenarios"]
        self.assertEqual(dependent["depends_on"], [first["id"]])
        self.assertEqual(dependent["status"], "dependent")
        self.assertEqual(other["status"], "ready")
