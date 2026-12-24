"""P15 strategy diagnostics and repairs are local to the draft, never business decisions."""
from copy import deepcopy
import unittest
from unittest.mock import patch

from apps.api.app.personal import agent_generation, delegate_checks, delegate_strategy as strategy
from apps.api.personal_tests.test_delegate_strategy import item, proposal, QUERY, UPLOAD


def design(entries, rows, **kwargs):
    reply = strategy._Strategies.model_validate(dict(strategies=rows))
    brief = "\n".join(i["rule"] for i in entries)
    with patch.object(agent_generation, "request_result", return_value=reply):
        return strategy.design(None, None, brief, entries, [], [], **kwargs)


class StrategyDiagnosis(unittest.TestCase):
    def test_local_business_trigger_is_separate_from_implementation(self):
        for rule in ("当用户点击“查询”按钮时，则页面显示“已就绪”。",
                     "操作：用户点击“查询”按钮，预期结果：页面显示“已就绪”。",
                     "场景05：点击“查询”按钮，页面显示“已就绪”。",
                     "点击“查询”按钮后应显示“已就绪”。"):
            with self.subTest(rule=rule):
                content = strategy.local(rule, rule, "检查查询结果")
                self.assertIsNotNone(content)
                cycle = dict(allow_writes=False, model_planning=False, entry_path="/home",
                             delegation=dict(requirement=rule, answers=[]))
                row = dict(source=rule, content=content)
                delegate_checks.check_source(cycle, row)
                plan = delegate_checks.compile_case(None, cycle, row, None)
                self.assertEqual([s["action"] for s in plan["steps"]], ["open", "click", "expect_text"])
                self.assertEqual(plan["steps"][1]["selector"], "查询")
                self.assertEqual(plan["steps"][2]["value"], "已就绪")

    def test_multi_quote_sequence_requires_every_action_and_matching_result(self):
        first = "用户点击“查询”按钮，页面显示“已就绪”。"
        second = "点击“刷新”按钮，页面显示“已完成”。"
        rule = first + "\n" + second
        brief = first + "\n点击“其他”按钮，页面显示“忽略”。\n" + second
        content = strategy.local(rule, brief, "复查状态")
        self.assertEqual([s["expected"] for s in content["steps"]], ["页面显示“已就绪”", "页面显示“已完成”"])
        self.assertFalse(strategy.grounded(rule, brief, dict(content, steps=content["steps"][:1])))
        self.assertFalse(strategy.grounded(rule, brief, dict(content, steps=content["steps"][::-1])))
        swapped = deepcopy(content)
        a, b = swapped["steps"]
        a["expected"], b["expected"] = b["expected"], a["expected"]
        self.assertFalse(strategy.grounded(rule, brief, swapped))
        conditional = first + "\n如果已有会话。\n" + second
        self.assertIsNone(strategy.local(conditional, conditional, "复查状态"))

    def test_format_repair_changes_no_rule_or_reviewed_case(self):
        raw = proposal("操作：用户点击“查询”按钮", '断言：页面显示"已就绪"')
        raw["content"]["precondition"] = "无前置条件"
        before = deepcopy(raw)
        self.assertFalse(strategy.grounded(QUERY, QUERY, raw["content"]))
        result, = design([item()], [raw])
        self.assertEqual(result["content"], proposal()["content"])
        self.assertTrue(result["normalized"])
        self.assertEqual(raw, before)
        forged = proposal("操作：用户点击“查询”按钮", '断言：页面显示"已 就绪"')
        error, = design([item()], [forged])
        self.assertEqual(error["code"], "expected_evidence")
        self.assertNotIn("content", error)

    def test_repair_feedback_identifies_fault_without_leaking_inputs(self):
        wrong = proposal("点击“其他客户的控件”按钮", identity="AC-005")
        wrong["content"]["steps"].insert(0, deepcopy(proposal()["content"]["steps"][0]))
        ok, fault = design([item(), item(QUERY, "AC-005")], [wrong, proposal()])
        self.assertEqual(ok, proposal())
        self.assertEqual(fault["verdict"], "unsupported")
        self.assertNotIn("content", fault)
        self.assertEqual(fault["code"], "target_mismatch")
        self.assertIn("第 2 步", fault["reason"])
        self.assertIn("控件", fault["reason"])
        self.assertNotIn("其他客户", str(fault))
        self.assertTrue(fault["suggestion"])
        self.assertTrue(fault["retryable"])

    def test_badly_paired_verdict_and_content_do_not_discard_peers(self):
        for invalid in (dict(content=None), dict(verdict="missing")):
            bad = proposal(identity="AC-005") | invalid
            ok, fault = design([item(), item(QUERY, "AC-005")], [bad, proposal()])
            self.assertEqual(ok, proposal())
            self.assertEqual(fault["code"], "strategy_format")
            self.assertTrue(fault["retryable"])
            self.assertNotIn("content", fault)

    def test_no_repair_can_silently_drop_a_condition_or_joined_assertion(self):
        for rule, code, retryable in (
            ("若用户已登录，点击“查询”按钮，页面显示“已就绪”。", "rule_prerequisite", False),
            ("连续3次点击“查询”按钮，页面显示“已就绪”。", "rule_repetition", False),
            ("查询后页面不显示“已就绪”。", "expected_evidence", True),
            ("查询后页面显示“已就绪”，并显示“已确认”。", "assertion_mismatch", True),
            (UPLOAD, "unsupported_operation", False),
        ):
            with self.subTest(rule=rule):
                fault, = design([item(rule)], [proposal()])
                self.assertEqual(fault["code"], code)
                self.assertEqual(fault["retryable"], retryable)
                self.assertNotIn("content", fault)
        omitted, = design([item()], [proposal("打开页面")])
        self.assertEqual(omitted["code"], "action_mismatch")
        self.assertIn("0 个", omitted["reason"])
        setup = proposal()
        setup["content"]["precondition"] = "已有会话"
        failure, = design([item()], [setup])
        self.assertEqual(failure["code"], "unverified_setup")

    def test_out_of_scope_operation_or_write_never_retried(self):
        issue = strategy.diagnose(QUERY, "示例：" + QUERY, proposal()["content"])
        self.assertEqual(issue["code"], "invalid_evidence")
        self.assertFalse(issue["retryable"])
        action = 'POST /orders {"id":"order-A"}'
        rule = action + " 返回 HTTP 201。"
        fault, = design([item(rule)], [proposal(action, "HTTP 201")])
        self.assertEqual(fault["code"], "write_denied")
        self.assertFalse(fault["retryable"])
        self.assertNotIn("order-A", str(fault))
        issue, = design([item(rule)], [proposal(action, "HTTP 202")], allow_writes=True)
        self.assertEqual(issue["code"], "api_plan")
        self.assertIn("第 1 步", issue["reason"])
        self.assertNotIn("order-A", str(issue))

    def test_only_business_questions_leave_implementation_review(self):
        technical = dict(id="AC-005", reason="请提供页面元素定位器。", verdict="missing")
        business = dict(id="AC-006", reason="查询后的标题应该保留还是重置？", verdict="missing")
        fault, pending = design([item(QUERY, "AC-005"), item("查询后处理标题。", "AC-006")],
                                [technical, business])
        self.assertEqual(fault["verdict"], "unsupported")
        self.assertEqual(fault["code"], "implementation_gap")
        self.assertTrue(fault["retryable"])
        self.assertEqual(pending, business)
