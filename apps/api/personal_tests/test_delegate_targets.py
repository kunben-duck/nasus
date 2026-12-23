"""A generated plan may use only the ordered interactions in the user's source."""
import unittest

from apps.api.app.personal import cycle_intent, delegate_checks


class DelegatedTargets(unittest.TestCase):
    def validate(self, action, source, writes=False, requirement=None):
        steps = cycle_intent.plan(dict(title="业务验证", precondition="", steps=[
            dict(action=action, expected="页面显示“已完成”")]), "/app")
        delegate_checks._validate_targets(steps, source, writes, requirement=requirement)

    def test_chinese_and_english_natural_actions(self):
        for action, source in [
            ("打开首页", "打开首页，页面显示“已完成”"),
            ("在城市输入框输入“上海”，点击“查询”按钮", "在城市输入框输入“上海”，点击“查询”按钮，页面显示“已完成”。"),
            ("在城市输入框输入“上海”，点击查询", "用户在“城市”中输入上海后点击查询，页面显示“已完成”。"),
            ("在地区下拉框选择“华东”，勾选“通知”，取消勾选“通知”", "地区选择华东，并勾选通知，然后取消勾选通知"),
            ("打开 /search，清空城市输入框，点击“保存”", "访问 /search 后，清空城市，点击“保存”按钮后显示结果"),
            ("点击保存", "用户点击保存按钮必须显示“已完成”"),
            ('Fill the City field with "Shanghai" and click "Search"', 'Enter "Shanghai" into City and click the Search button.'),
            ('Select "East" from "Region"', 'Select "East" from Region dropdown.'),
            ('Check "Updates", uncheck "Updates"', 'Check Updates and then uncheck Updates.'),
        ]:
            for writes in (True, False):
                with self.subTest(action=action, writes=writes):
                    self.validate(action, source, writes)

    def test_reject_implicit_controls_for_mutations(self):
        self.validate("输入“上海”", "输入“上海”后显示结果")
        with self.assertRaises(delegate_checks.NeedsInput):
            self.validate("输入“上海”", "输入“上海”后显示结果", writes=True)

    def test_click_aliases_have_the_same_target_in_compilation_and_admission(self):
        for verb in ("按动", "轻触", "点选", "按一下", "activate ", "hit "):
            with self.subTest(verb=verb):
                source = verb + "『查询』，页面显示『可配送』。"
                self.validate(verb + "『查询』", source)
                self.validate("点击“查询”按钮", source)
                with self.assertRaises(delegate_checks.NeedsInput):
                    self.validate("点击“查询”按钮", source, requirement="不得" + source)
        self.validate("点击查询", "轻触『查询』以核对配送范围，页面显示『可配送』。")
        self.validate("点击查询", "轻触『查询』按钮以核对配送范围，页面显示『可配送』。")
        for source in ("按动查询历史", "轻触『查询历史』以核对配送范围", "轻触查询以核对结果",
                       "reactivate 『查询』", "提示“按动『查询』以检查配送”"):
            with self.subTest(source=source), self.assertRaises(delegate_checks.NeedsInput):
                self.validate("点击查询", source)

    def test_invented_controls_inputs_extra_reordered_or_disallowed_actions(self):
        for action, source in [
            ("点击发布", "点击保存后，页面显示“发布”"),
            ("点击保存", "点击保存草稿后，页面显示“已完成”"),
            ("点击保存", "保存按钮不可用"),
            ("点击提交", "不要点击提交"),
            ("点击删除", "严禁点击“删除”按钮"),
            ("点击保存", "不点击保存按钮"),
            ("勾选通知", "取消勾选通知"),
            ("取消勾选通知", "确认已勾选通知"),
            ("在城市中输入“上海”", "在城市中输入“上海市”"),
            ("在金额输入框输入“1”", "在金额输入框输入100"),
            ("在城市中输入“上海”", "在城市中输入“北京”，在目的地中输入“上海”"),
            ("在城市中输入“上海”", "不要在城市中输入“上海”"),
            ("清空城市", "在城市中输入上海"),
            ("点击保存，点击保存", "点击保存后显示“已完成”"),
            ("点击保存，点击查询", "点击查询，点击保存"),
            ("打开 /orders", "打开 /orders/42"),
            ("打开 /orders", "打开 /orders?tab=pending"),
            ("打开 /orders", "路径为 /orders"),
            ("打开 /orders", "禁止访问 /orders"),
            ('Click "Save"', 'Do not click the Save button.'),
            ('Type "AB" in City', 'Type "ab" in City.'),
        ]:
            for writes in (True, False):
                with self.subTest(action=action, source=source, writes=writes), self.assertRaises(delegate_checks.NeedsInput):
                    self.validate(action, source, writes)

    def test_cropped_excerpts_cannot_omit_prohibition_or_change_target(self):
        for brief in ("请勿点击保存", "用户禁止点击保存", "点击保存草稿", "点击保存后继续。但不得点击保存。"):
            with self.subTest(brief=brief), self.assertRaises(delegate_checks.NeedsInput):
                self.validate("点击保存", "点击保存", requirement=brief)
