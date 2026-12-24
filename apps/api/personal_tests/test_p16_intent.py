"""P16 local business planning and the independent proposal / replay checks."""
from copy import deepcopy
import unittest

from apps.api.app.personal import (cycle_business as business, cycle_intent as intent, cycle_ui,
                                   delegate_checks as checks, delegate_coverage as coverage,
                                   delegate_strategy as strategy)

EXISTING = "已有会话仅上传“预算.v2.xlsx”后，原会话标题保持不变。"
NEW = "仅上传“预算.v2.xlsx”时，新建会话标题显示“预算.v2”。"
DOWNLOAD = "点击“导出”按钮，下载文件“用例.xlsx”。"
TURNS = "依次发送“你好”、“回款计划”、“再查一遍”，会话标题发生变化且长度不超过50个字符。"
PER_TURN = "发送“你好”，回复包含“好”，再发送“查预算”，回复包含“预算”。"
PRESS = "在“搜索”输入框按下 Enter，页面显示“完成”。"
DRAG = "将“任务”拖动到“完成”，页面显示“完成”。"


class BusinessIntent(unittest.TestCase):
    def compile(self, rule, *, writes=True, brief=None):
        brief = brief or rule
        content = strategy.local(rule, brief, "检查业务结果", allow_writes=writes)
        self.assertIsNotNone(content, rule)
        self.assertTrue(strategy.needs_design(rule))
        self.assertEqual(strategy.diagnose(rule, brief, content, allow_writes=writes), None)
        row = dict(source=rule, content=content)
        cycle = dict(allow_writes=writes, model_planning=False, entry_path="/app#/chat",
                     delegation=dict(requirement=brief, answers=[]))
        checks.check_source(cycle, row)
        result = checks.compile_case(None, cycle, row, None)
        self.assertEqual(result["plan_source"], "local")
        steps = result["steps"]
        self.assertEqual(intent.validate(content, cycle["entry_path"], steps[1:]), steps)
        checked = cycle_ui.check_coverage(steps, content, cycle["entry_path"])
        self.assertEqual(business.requires_write(checked), business.requires_write(steps))
        self.assertEqual(coverage.links([rule], [row]), [[dict(row=0, step=n)
                                                          for n in range(1, len(content["steps"]) + 1)]])
        return content, steps

    def test_file_and_title_preconditions_are_separate_from_assertions(self):
        for rule, initial, check, expected in ((EXISTING, "", "expect_unchanged", ""),
                                               (NEW, "empty", "expect_title", "预算.v2")):
            with self.subTest(rule=rule):
                _, steps = self.compile(rule, brief="验收条件：\n" + rule + "\n" + DOWNLOAD)
                self.assertEqual([(s["action"], s["selector"], s["value"]) for s in steps[1:]], [
                    ("capture", "会话标题", initial), ("upload", "", "预算.v2.xlsx"), (check, "会话标题", expected)])
        _, steps = self.compile("会话不存在，在“附件”上传文件“预算.v2.xlsx”，会话标题显示“预算.v2”。")
        self.assertEqual((steps[1]["value"], steps[2]["selector"]), ("empty", "附件"))

    def test_download_once_and_assert_nonempty_and_optional_name(self):
        for rule, name in ((DOWNLOAD, "用例.xlsx"), ("点击“导出”链接，下载文件。", "")):
            _, steps = self.compile(rule, writes=False)
            self.assertEqual([(s["action"], s["selector"], s["value"]) for s in steps[1:]], [
                ("download", "导出", name), ("expect_download", "", name)])

    def test_every_message_and_all_assertions_are_preserved(self):
        content, steps = self.compile(TURNS)
        self.assertEqual([(s["action"], s["value"]) for s in steps[1:]], [
            ("capture", ""), ("send", "你好"), ("send", "回款计划"), ("send", "再查一遍"),
            ("expect_changed", ""), ("expect_length", "50")])
        for original, replacement in (("、“回款计划”", ""), ("“你好”", "“其它内容”"), ("50", "51"),
                                      ("发生变化", "保持不变"), ("且长度不超过50个字符", "")):
            altered = deepcopy(content)
            altered["steps"] = [{k: v.replace(original, replacement) for k, v in s.items()}
                                for s in content["steps"]]
            self.assertFalse(strategy.grounded(TURNS, TURNS, altered, allow_writes=True))
            self.assertEqual(coverage.links([TURNS], [dict(source=TURNS, content=altered)]), [[]])

    def test_each_new_reply_is_bound_to_its_turn(self):
        for rule in (PER_TURN, PER_TURN.replace("，再发送", "。\n再发送")):
            content, steps = self.compile(rule)
            self.assertEqual([(s["source_step"], s["action"], s["value"]) for s in steps[1:]], [
                (1, "send", "你好"), (1, "expect_reply", "好"), (2, "send", "查预算"), (2, "expect_reply", "预算")])
            swapped = dict(content, steps=content["steps"][::-1])
            self.assertFalse(strategy.grounded(rule, rule, swapped, allow_writes=True))
            self.assertEqual(coverage.links([rule], [dict(source=rule, content=swapped)]), [[]])
        _, steps = self.compile("在“问题”输入框依次发送“好，继续”、“结果呢？”，最后回复包含“完成”。")
        self.assertEqual([(s["selector"], s["value"]) for s in steps[1:]],
                         [("问题", "好，继续"), ("问题", "结果呢？"), ("", "完成")])

    def test_explicit_character_count_generates_only_the_requested_boundary_data(self):
        conditions = "，回复包含“完成”，会话标题长度不超过50个字符。"
        for action, size in (("在“问题”输入框发送51个中文字符", 51), ("发送包含换行和多余空格的60个字符", 60)):
            rule = action + conditions
            content, steps = self.compile(rule)
            message = steps[1]["value"]
            self.assertEqual(len(message), size)
            self.assertEqual(message, intent.plan(content, "/")[1]["value"])
            self.assertEqual(steps[-1]["value"], "50")
            self.assertIn(action, content["steps"][0]["action"])
            self.assertIsNone(strategy.local(rule, rule, "检查"))
            if size == 60:
                self.assertIn("\n", message)
                self.assertIn("  ", message)
            else:
                self.assertTrue(all("\u4e00" <= ch <= "\u9fff" for ch in message))
                self.assertEqual(steps[1]["selector"], "问题")
            with self.assertRaises(ValueError):
                intent.validate(content, "/", [dict(steps[1], value=message + "字"), *steps[2:]])
        for action in ("发送超长消息", "发送501个字符", "发送包含换行和多余空格的2个字符", "发送至少50个字符"):
            self.assertIsNone(business.draft(action + conditions))

    def test_restricted_file_diagnostic_does_not_echo_a_path(self):
        rule = "上传文件“C:/user/example.xlsx”，页面显示“成功”。"
        issue = strategy._rule_gap(rule, allow_writes=True)
        self.assertEqual(issue["code"], "unsupported_file")
        self.assertNotIn("example", str(issue))
        self.assertFalse(issue["retryable"])

    def test_write_scope_is_independent_of_the_plan(self):
        for rule in (EXISTING, TURNS, PRESS, DRAG):
            with self.subTest(rule=rule):
                content, steps = self.compile(rule)
                self.assertIsNone(strategy.local(rule, rule, "检查", allow_writes=False))
                denied = strategy.diagnose(rule, rule, content)
                self.assertIn("未授权", denied["reason"])
                self.assertFalse(denied["retryable"])
                with self.assertRaisesRegex(checks.NeedsInput, "未授权"):
                    checks._validate_targets(steps, rule, False)
        _, steps = self.compile(PRESS.replace("Enter", "Tab"), writes=False)
        self.assertEqual((steps[1]["selector"], steps[1]["value"]), ("搜索", "Tab"))

    def test_no_quoted_example_negative_or_omitted_prerequisite_is_actionable(self):
        for prefix in ("示例：", "如付款成功，", "不得", "提示文案：", "本轮禁止上传文件。\n",
                       "禁止上传“预算.v2.xlsx”。\n"):
            with self.subTest(prefix=prefix):
                self.assertIsNone(strategy.local(EXISTING, prefix + EXISTING, "检查", allow_writes=True))
        for rule in ("页面显示“请上传文件”。", "点击“下载”按钮，页面显示“禁止下载”。"):
            content = strategy.local(rule, rule, "检查")
            self.assertIsNotNone(content)
            self.assertFalse(business.dynamic(intent.plan(content, "/")))

    def test_unsupported_rules_do_not_lose_preconditions_counts_or_failures(self):
        for rule in ("重复3次上传“预算.v2.xlsx”，标题保持不变。", "发送问题，回复包含“完成”。",
                     "仅上传“预算.v2.xlsx”，点击“提交”按钮，标题保持不变。",
                     "如果有权限，" + TURNS, "会话不存在，上传“预算.v2.xlsx”后，标题保持不变。",
                     "未经核对的前提。\n" + EXISTING, "禁止" + PRESS,
                     "发送“你好”，回复不包含“错误”。", "上传“../../财务.csv”，页面显示“上传成功”。",
                     "上传“CON.txt”，页面显示“上传成功”。", "上传“测试.exe”，页面显示“上传成功”。"):
            with self.subTest(rule=rule):
                self.assertIsNone(business.draft(rule))
                self.assertIsNone(strategy.local(rule, rule, "检查", allow_writes=True))

    def test_replay_and_proposals_cannot_replace_actions_or_skip_a_baseline(self):
        content, steps = self.compile(EXISTING)
        for modified in (steps[:1] + steps[2:], [*steps[:2], dict(steps[2], value="其他.xlsx"), steps[-1]],
                         [steps[0], dict(steps[1], value="empty"), *steps[2:]],
                         [steps[0], dict(steps[2], action="click", selector="上传", value=""),
                          dict(steps[-1], action="expect_visible")]):
            with self.subTest(modified=modified):
                with self.assertRaises(ValueError):
                    cycle_ui.check_coverage(modified, content, "/app#/chat")
                with self.assertRaises(checks.NeedsInput):
                    checks._validate_targets(modified, EXISTING, True)
                with self.assertRaises(ValueError):
                    intent.validate(content, "/app#/chat", modified[1:])
