"""A fragmented model assessment must not strand two complete first-turn scenarios."""
import unittest
from unittest.mock import patch

from apps.api.app.personal import cycle_business, cycle_execution, cycle_intent, delegate_acceptance, delegate_dialogue
from apps.api.personal_tests import test_delegate_p14
from apps.api.personal_tests.test_p19_dialogue import BRIEF, FIRST, SECOND, cycle


SEPARATE_RESULTS = BRIEF.replace("，回复", "。\n预期结果：回复")
INLINE_MODES = BRIEF.replace("场景一：普通对话\n", "普通对话：").replace("场景二：知识问答\n", "知识问答：")
SEPARATE_FRAGMENTS = [FIRST.split("，")[0], *SECOND.split("，")[:2]]
INLINE_FRAGMENTS = [FIRST, SECOND.split("，")[0], SECOND]


class DialogueDesignRecovery(unittest.TestCase):
    def setUp(self):
        self.plan = test_delegate_p14.StrategyFlow()
        self.addCleanup(self.plan.doCleanups)
        self.plan.setUp()
        self.f = self.plan.f
        self.reviews = []

        # If planning falls back to the offline model, it supplies three
        # fragments. The old checklist then added two more incomplete rules.
        def hook(phase, user, result):
            self.plan.hook(phase, user, result)
            if phase == "planning":
                result.update(points=[dict(title="测试对话", source="AC-001")], reuse=[], revisions=[], questions=[])
            if phase == "review":
                self.reviews.append(user["cases"])

        self.f.hook = hook
        self.plan.explanation = "无法基于当前片段核验该操作。"

    def prepare(self, requirement, fragments, *, writes=True):
        self.plan.rules = fragments
        with self.f.ws.transaction(write=True) as db:
            db.execute("UPDATE designs SET requirement=? WHERE id='req'", (requirement,))
        self.f.start(allow_writes=writes, prepare_sessions=writes)
        with patch.object(cycle_execution, "execute") as execute:
            self.assertTrue(self.f.service.run_next())
        return execute

    def assert_turns(self, requirement, fragments):
        execute = self.prepare(requirement, fragments)
        self.assertEqual(execute.call_count, 1, self.f.read()["delegation"]["issue"])
        cycle = execute.call_args.args[1]
        d, cases = cycle["delegation"], cycle["cases"]
        self.assertEqual(d["stage"], "execution")
        self.assertFalse(d["questions"])
        self.assertFalse(d.get("deferred_criteria"))
        self.assertTrue(delegate_acceptance.valid(d))
        self.assertEqual(len(cases), 2)
        self.assertEqual(d["criteria"], [case["basis"] for case in cases])
        self.assertEqual([item["criterion"] for item in d["coverage"]], d["criteria"])
        self.assertEqual(len(self.reviews), 1)
        self.assertEqual([row["source"] for row in self.reviews[0]], d["criteria"])
        self.assertEqual([case["environment"]["instance"] for case in cases], ["AC-001", "AC-002"])
        for case, clicks, query, answer, keyword in (
            (cases[0], [], "法国的首都是哪座城市？请只回答中文城市名", "巴黎", "法国"),
            (cases[1], ["Agent", "知识问答"], "太阳系中最大的行星是哪一颗？请只回答中文名称", "木星", "行星"),
        ):
            self.assertEqual(case["environment"]["mode"], "fresh")
            self.assertIn(case["basis"], requirement)
            for literal in [*clicks, query, f"回复包含“{answer}”", "会话标题发生变化", f"会话标题包含“{keyword}”"]:
                self.assertIn(literal, case["basis"])
            self.assertEqual([(s["action"], s["selector"], s["value"]) for s in case["steps"]], [
                ("open", "", ""), ("capture", "会话标题", ""),
                *(("click", name, "") for name in clicks),
                ("send", "", query), ("expect_reply", "", answer),
                ("expect_changed", "会话标题", ""), ("expect_text", "会话标题", keyword),
            ])

    def test_expected_results_on_separate_lines(self):
        self.assert_turns(SEPARATE_RESULTS, SEPARATE_FRAGMENTS)

    def test_mode_labels_on_action_lines(self):
        self.assert_turns(INLINE_MODES, INLINE_FRAGMENTS)

    def test_markdown_headings_with_choice_after_agent_trigger(self):
        choice = SECOND.replace("按钮，点击", "按钮后选择")
        requirement = f"## 验收条件\n\n### 场景一：普通对话\n{FIRST}\n\n**场景二：知识问答**\n{choice}"
        self.assert_turns(requirement, [FIRST, choice.split("，")[0], choice])
        self.assertIn("按钮后选择“知识问答”", self.reviews[0][1]["content"]["steps"][0]["action"])

    def test_numbered_acceptance_headings_with_separate_expectation_fields(self):
        requirement = (SEPARATE_RESULTS.replace("场景一：", "### 验收条件 1：")
                       .replace("场景二：", "### 验收条件 2：").replace("预期结果：", "预期结果：\n"))
        self.assert_turns(requirement, SEPARATE_FRAGMENTS)

    def test_mode_headings_never_supply_or_override_the_selected_mode(self):
        for requirement in (
            "知识问答：" + FIRST, "普通对话：" + SECOND,
            "## 场景二：知识问答\n" + SECOND.replace("知识问答", "其他模式"),
            "## 验收条件：仅供参考\n" + FIRST,
            "### 场景一\n### 场景二\n" + SECOND,
            "禁止发送：" + FIRST, "仅在管理员模式下：" + FIRST,
            SECOND.replace("点击“知识问答”", "不要选择“知识问答”"),
            SECOND.replace("点击“Agent”按钮，点击", "选择"),
            SECOND.replace("点击“Agent”按钮，点击", "点击“工具”按钮，选择"),
        ):
            with self.subTest(requirement=requirement):
                self.assertFalse(delegate_dialogue.contract(cycle(requirement)))

    def test_prohibition_of_selecting_the_named_agent_blocks_its_menu_click(self):
        source = SECOND.replace("点击“知识问答”", "选择“知识问答”")
        steps = cycle_intent.plan(cycle_business.plan(source, ""), "/")
        with self.assertRaisesRegex(ValueError, "禁止"):
            cycle_business.validate_targets(steps, source, True, "禁止选择“知识问答”。\n" + source)

    def test_additional_prohibition_cannot_be_removed_as_a_heading(self):
        execute = self.prepare("禁止发送消息。\n" + INLINE_MODES, INLINE_FRAGMENTS)
        execute.assert_not_called()
        self.assertFalse(self.f.read()["cases"])

    def test_read_only_cycle_does_not_inherit_write_permissions(self):
        execute = self.prepare(SEPARATE_RESULTS, SEPARATE_FRAGMENTS, writes=False)
        execute.assert_not_called()
        detail = self.f.read()
        self.assertFalse(detail["allow_writes"])
        self.assertFalse(detail["prepare_sessions"])
        self.assertFalse(detail["cases"])
