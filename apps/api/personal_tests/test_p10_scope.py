"""Clarification scope must neither expand nor silently shrink the acceptance checklist."""
import unittest

from apps.api.app.personal import delegate_coverage as coverage


RULES = [
    "GET /delivery 返回 HTTP 200，available = true。",
    "GET /region 返回 HTTP 200，enabled = true。",
    "在“城市”输入框输入“上海”，点击“查询”按钮，页面显示“可配送”。",
]
OBSERVATION = "页面只核对原文操作后的可见结果，不要求查明接口联动关系，也不测试其他前置状态或异常分支。"
FIRST = ("三个场景分别从授权环境独立验证，互不依赖。测试数据由环境提供，直接读取现状并与原文预期比较，"
         "不需要设置或修改数据。" + OBSERVATION)
SECOND = "只有三项验收条件，均以原始三行需求为准。上一条补充全部是范围说明，不作为独立验收条件。没有第四项，不添加其他测试点。"
PREFIX = "范围说明：三条验收条件相互独立，现有环境已准备全部测试数据，接口只读取当前结果，页面从授权入口开始，三项无需联动，不扩展其他场景。"


class ScopeTests(unittest.TestCase):
    def test_clarifications_do_not_create_a_fourth_criterion(self):
        for answers in ([], [FIRST], [FIRST, SECOND]):
            with self.subTest(answers=len(answers)):
                brief = "\n".join([*RULES, *answers])
                self.assertEqual(coverage.checklist(brief, RULES, answers=answers), RULES)
                self.assertEqual(coverage.checklist(brief, [], answers=answers), RULES)
                self.assertEqual(list(coverage.scope_notes(answers)), answers)

    def test_model_may_have_extracted_the_entire_answer_or_only_the_observation(self):
        answers = [FIRST, SECOND]
        brief = "\n".join([PREFIX, *RULES, *answers])
        for extra in (PREFIX, FIRST, SECOND, OBSERVATION, OBSERVATION[:-1], OBSERVATION.split("，")[0]):
            with self.subTest(extra=extra):
                self.assertEqual(coverage.checklist(brief, [*RULES, extra], answers=answers), RULES)
        self.assertIn(OBSERVATION[:-1], coverage.scope_fragments(answers))
        self.assertEqual(coverage.evidence_text(brief), brief)

    def test_filtering_also_applies_without_multi_action_ui(self):
        for rule in (RULES[0], "点击“查询”按钮，页面显示“可配送”。"):
            self.assertEqual(coverage.checklist(rule + "\n" + OBSERVATION, [rule, OBSERVATION],
                                                answers=[OBSERVATION]), [rule])

    def test_only_complete_consistent_scope_replies_allow_local_planning(self):
        for note in (FIRST, SECOND, PREFIX, FIRST.replace("，", ", ").replace("。", "；\n"),
                     SECOND.replace("三", "3").replace("四", "4")):
            with self.subTest(note=note):
                self.assertTrue(coverage.scope_only(note, count=3))
                self.assertFalse(coverage.scope_only(note, count=2))
        for extra in ("请先登录。", "必须先查询接口。", "只验证前两项。", "不执行第一个请求。",
                      "页面必须与接口联动。", "GET /delivery 不得调用。", "改为“北京”。", "不对。", "前提是",
                      "只有两项验收条件。", "不提交表单。", "点击页面应显示未启用是到达该结果的连续操作。"):
            with self.subTest(extra=extra):
                self.assertFalse(coverage.scope_only(PREFIX + extra))
                self.assertFalse(list(coverage.scope_notes([FIRST + extra])))

    def test_additional_conditions_cannot_be_disguised_as_field_echo_explanations(self):
        note = "本次只有一项验收条件，以原需求为准。点击链接和填写后应显示成功是到达该结果的连续操作，不单独验收。"
        self.assertFalse(coverage.scope_only(note, count=1))
        self.assertFalse(coverage.scope_only("三场景独立，只有两项验收条件。"))
        self.assertFalse(coverage.scope_only("范围说明：。"))

    def test_mixed_answer_preserves_new_requirements_and_negations(self):
        for extra in (RULES[0].replace("true", "false"), "点击“查询”按钮，页面不显示“可配送”。",
                      "另外点击“保存”按钮，页面显示“已保存”。", "页面应保持可见。"):
            answer = FIRST + extra
            with self.subTest(extra=extra):
                brief = "\n".join([*RULES, answer, SECOND])
                actual = coverage.checklist(brief, RULES + [OBSERVATION], answers=[answer, SECOND])
                self.assertEqual(actual, [*RULES, extra])
                self.assertEqual(coverage.checklist(brief, actual, answers=[answer, SECOND]), actual)
                self.assertFalse(coverage.scope_only(answer))

    def test_same_sentence_with_a_new_outcome_is_not_a_pure_scope_note(self):
        answer = "页面只核对原文操作后的可见结果，点击“配送”后还应显示“已送达”。"
        self.assertFalse(coverage.scope_only(answer))
        self.assertIn(answer, coverage.checklist(RULES[0] + "\n" + answer, [RULES[0]], answers=[answer]))
