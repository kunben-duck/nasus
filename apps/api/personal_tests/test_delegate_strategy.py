"""P14 local inference and the independent model boundary. No live gateway required."""
import json
import unittest
from unittest.mock import patch

from apps.api.app.personal import (agent_generation, agent_model, delegate_checks, delegate_strategy,
                                    node_output, provider)


QUERY = "查询后页面显示“已就绪”。"
UPLOAD = "已有会话仅上传“预算.v2.xlsx”后，原会话标题保持不变。"


def item(rule=QUERY, identity="AC-015"):
    return dict(id=identity, rule=rule, statement=rule)


def proposal(action="点击“查询”按钮", expected="页面显示“已就绪”", *, identity="AC-015"):
    content = dict(title="查询结果", precondition="", steps=[dict(action=action, expected=expected)])
    return dict(id=identity, verdict="designed", reason="按原文核对可见结果", content=content)


class LocalStrategy(unittest.TestCase):
    def test_compiles_short_triggers_without_extra_actions(self):
        for rule, action, expected, check in (
            (QUERY, "点击“查询”按钮", "页面显示“已就绪”", "expect_text"),
            ("搜索后，页面不应显示“已删除”。", "点击“搜索”按钮", "页面不应显示“已删除”", "expect_hidden"),
            ("用户搜索后页面跳转到“/orders”。", "点击“搜索”按钮", "页面跳转到“/orders”", "expect_url"),
            ("按下“刷新”按钮，页面显示“已更新”。", "按下“刷新”按钮", "页面显示“已更新”", "expect_text"),
            ("单击“下一步”按钮后页面显示“完成”。", "单击“下一步”按钮", "页面显示“完成”", "expect_text"),
            ("页面显示“欢迎”。", "打开页面", "页面显示“欢迎”", "expect_text"),
        ):
            with self.subTest(rule=rule):
                content = delegate_strategy.local(rule, rule, "检查")
                self.assertEqual(content["steps"], [dict(action=action, expected=expected)])
                cycle = dict(allow_writes=False, model_planning=False, entry_path="/home",
                             delegation=dict(requirement=rule, answers=[]))
                row = dict(source=rule, content=content)
                delegate_checks.check_source(cycle, row)
                plan = delegate_checks.compile_case(None, cycle, row, None)
                self.assertEqual(plan["steps"][0]["path"], "/home")
                self.assertEqual(plan["steps"][-1]["action"], check)
                self.assertEqual(len(plan["steps"]), 2 if action == "打开页面" else 3)

    def test_checks_original_request_and_every_observation(self):
        for rule in ["GET /items 返回 HTTP 200，ok = true。", "查询后，页面显示“甲”，并显示“乙”。"]:
            draft = delegate_strategy.local(rule, rule, "核对")
            self.assertTrue(draft)
            self.assertIsNone(delegate_strategy.local(rule, "示例：" + rule, "核对"))
            self.assertIsNone(delegate_strategy.local(rule, "禁止" + rule, "核对"))

    def test_no_fabricated_step_for_unsupported_or_ambiguous_rules(self):
        for rule in (UPLOAD, "用户第四次提问后触发补偿。", "标题不超过50个字符。", "待确认", "查询后",
                     "搜索后显示什么？", "若首次登录，页面显示“开始”。", "查询后，打开页面。"):
            with self.subTest(rule=rule):
                self.assertIsNone(delegate_strategy.local(rule, rule, "核对"))

    def test_only_pure_design_prompts_are_filtered(self):
        for question in ("请明确测试步骤。", "请提供可执行步骤", "提供控件选择器", "请给出具体的操作步骤",
                         "第 15 条验收条件缺少可执行步骤，请明确操作与预期。",
                         "第 15 条验收条件缺少对应的测试点，请补充具体操作与预期。",
                         "第 15 条验收条件没有对应的断言，请核对操作与预期。"):
            self.assertTrue(delegate_strategy.technical(question), question)
        for question in ("操作后标题是否应保持不变？", "请明确测试步骤，上传后标题覆盖还是保留？",
                         "无法模拟失败，是否排除失败情况？", "查询结果的展示规则是什么？"):
            self.assertFalse(delegate_strategy.technical(question), question)


class ModelStrategy(unittest.TestCase):
    def setUp(self):
        self.config = provider.ModelConfig(name="offline", model="offline", url="https://model.invalid")
        self.events = []
        recorder = node_output.Recorder("strategy", lambda **event: self.events.append(event))
        self.key = "offline-test-key"
        recorder.protect(self.key)
        self.enterContext(recorder.bind())
        self.send = self.enterContext(patch.object(agent_model, "post_chat"))

    def design(self, entries, results, *, brief=None, memory=(), observations=(), **options):
        text = json.dumps(dict(strategies=results), ensure_ascii=False)
        self.send.return_value = dict(choices=[dict(message=dict(role="assistant", content=text), finish_reason="stop")])
        brief = brief or "\n".join(e["rule"] for e in entries)
        return delegate_strategy.design(self.config, self.key, brief, entries, list(memory), observations, **options)

    def test_matches_each_identifier_and_uses_only_relevant_control_hints(self):
        memory = [dict(id="Q-010", source="user", status="resolved", question="预期是什么？", answer="显示已就绪")]
        hints = [dict(name="查询", role="button", value="irrelevant"), dict(name="其他", role="button")]
        blocked = dict(id="AC-016", verdict="unsupported", reason="当前无法验证文件上传")
        result = self.design([item(), item(UPLOAD, "AC-016")], [blocked, proposal()], memory=memory,
                             observations=hints, feedback="保留否定", output_limit=5000)
        self.assertEqual(result, [proposal(), blocked])
        request = self.send.call_args.args[2]
        self.assertNotIn("tools", request)
        self.assertEqual(request["max_tokens"], 5000)
        user = json.loads(request["messages"][1]["content"])
        self.assertEqual(user["decision_memory"], memory)
        self.assertEqual(user["observations"], [dict(name="查询", role="button")])
        self.assertEqual(user["feedback"], "保留否定")
        self.assertNotIn(QUERY, str(self.events))

    def test_accepts_multiple_confirmed_sources_without_borrowing_from_neighbor(self):
        rule = "点击“查询”按钮。\n页面显示“已就绪”。"
        brief = rule.replace("\n", "\n点击“刷新”按钮，页面显示“已完成”。\n")
        draft, = self.design([item(rule)], [proposal()], brief=brief)
        self.assertEqual(draft["verdict"], "designed")
        for invalid in (proposal(action="点击“刷新”按钮"), proposal(expected="页面显示“已完成”")):
            result, = self.design([item(rule)], [invalid], brief=brief)
            self.assertEqual(result["verdict"], "unsupported")
            self.assertNotIn("content", result)

    def test_omitted_actions_unverified_expectations_and_observations_never_become_proof(self):
        for rule, bad in (
            (QUERY, proposal(action="打开页面")),
            (QUERY, proposal(expected="页面显示“查询”")),
            ("点击“查询”后页面显示“已就绪”。", proposal(expected="“查询”")),
            (QUERY, proposal(action="点击“查询”按钮，点击“保存”按钮")),
            ("查询后页面不显示“已就绪”。", proposal()),
            ("查询后页面显示“已就绪”，并显示“已确认”。", proposal()),
            ("上传文件后，点击“查询”按钮，页面显示“已就绪”。", proposal()),
            ("若订单余额大于100，点击“查询”按钮，页面显示“已就绪”。", proposal()),
            ("连续3次点击“查询”按钮，页面显示“已就绪”。", proposal()),
            ("先调用标题总结服务，点击“查询”按钮，页面显示“已就绪”。", proposal()),
            ("发送问题后，页面显示“已就绪”。", proposal(action="打开页面")),
            ("点击“审核”按钮，点击“查询”按钮，页面显示“已就绪”。", proposal()),
            ("GET /orders 返回 HTTP 200，count = 2。", proposal("GET /orders", "HTTP 200")),
            ("GET /orders 返回 HTTP 200。", proposal("GET /orders/other", "HTTP 200")),
        ):
            with self.subTest(rule=rule):
                answer, = self.design([item(rule)], [bad], observations=[dict(name="查询", role="button")])
                self.assertEqual(answer["verdict"], "unsupported")
                self.assertNotIn("content", answer)

    def test_write_requires_explicit_authorization_and_an_exact_body(self):
        action = 'POST /orders {"item":"A"}'
        rule = action + " 返回 HTTP 201。"
        draft = proposal(action, "HTTP 201")
        denied, = self.design([item(rule)], [draft])
        self.assertEqual(denied["verdict"], "unsupported")
        self.assertIn("未授权", denied["reason"])
        authorized, = self.design([item(rule)], [draft], allow_writes=True)
        self.assertEqual(authorized, draft)
        changed, = self.design([item(rule)], [proposal(action.replace('"A"', '"B"'), "HTTP 201")],
                               allow_writes=True)
        self.assertEqual(changed["verdict"], "unsupported")

    def test_technical_limit_does_not_ask_user_to_design_tests(self):
        business = dict(id="AC-016", reason="标题截断应按固定值还是配置值？", verdict="missing")
        conflict = dict(id="AC-017", reason="上限同时规定 50 和 60。", verdict="conflict")
        result = self.design([item(UPLOAD), item("标题会截断。", "AC-016"), item("上限 50 或 60。", "AC-017")],
                             [dict(id="AC-015", verdict="missing", reason="请明确操作与预期。"), business, conflict])
        self.assertEqual(result[0]["verdict"], "unsupported")
        self.assertEqual(result[1:], [business, conflict])

    def test_rejects_foreign_missing_and_duplicate_identifiers(self):
        for inputs in ([], [item(), item()], [item(identity=str(i)) for i in range(6)]):
            with self.assertRaises(provider.ModelError):
                self.design(inputs, [])
        self.send.assert_not_called()
        for results in ([], [proposal(), proposal()], [proposal(identity="AC-099")],
                        [proposal() | dict(verdict="missing")], [proposal() | dict(content=None)]):
            with self.assertRaises(agent_generation.InvalidResult):
                self.design([item()], results)

    def test_unauthorized_fields_and_uncertain_transport_abort(self):
        for field in ("script", "signature"):
            with self.assertRaises(provider.ModelError) as caught:
                self.design([item()], [proposal() | {field: True}])
            self.assertNotIsInstance(caught.exception, agent_generation.InvalidResult)
        # An unsolicited boolean grant is discarded and cannot enable the write.
        rule = 'POST /orders {"item":"A"} 返回 HTTP 201。'
        claim = proposal('POST /orders {"item":"A"}', "HTTP 201") | dict(allow_writes=True)
        result, = self.design([item(rule)], [claim])
        self.assertEqual(result["verdict"], "unsupported")
        self.assertIn("未授权", result["reason"])
        self.send.reset_mock()
        self.send.side_effect = provider.ModelError("响应未知", unknown=True)
        with self.assertRaises(provider.ModelError) as caught:
            self.design([item()], [proposal()])
        self.assertTrue(caught.exception.unknown)
        self.send.assert_called_once()
