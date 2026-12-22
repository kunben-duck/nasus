"""Ordinary chat through the real dispatcher without model calls or business requests."""
import unittest

from apps.api.app.personal import agent_proposal, agent_store as store
from apps.api.app.personal.storage import Conflict
from apps.api.personal_tests import test_agent_proposal as fixture

ECHO = "点击“创建账号”链接，在“姓名”输入框输入“测试样例”，“姓名”输入框的值为“测试样例”。"
LINK = "点击“创建账号”链接，页面显示“创建 Nasus 账号”。"
READ = "GET /delivery 返回 HTTP 200，available = true。"


class LocalIntentTests(unittest.TestCase):
    def setUp(self):
        self.f = fixture.ProposalTests()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()

    def assert_no_execution(self):
        self.assertFalse(self.f.service.process_next())
        with self.f.ws.transaction() as db:
            for table in ("agent_calls", "cases", "test_cycles"):
                self.assertFalse(db.execute(f"SELECT 1 FROM {table}").fetchone())

    def test_original_audit_phrasings_prepare_only_a_scoped_proposal(self):
        for command in ("帮我全程测试", "帮我执行自动化测试", "帮我执行 UI 自动化测试", "帮我重新跑一次全程测试",
                        "帮我全程测试登录页", "帮我重新测试一遍当前的全量功能", "请帮我全程测试登录页面",
                        "请测试登录页面", "帮我测试一下登录功能"):
            with self.subTest(command=command):
                self.assertIn(LINK, self.f.brief(self.f.send(command + "，" + LINK)))
        self.assert_no_execution()

    def test_channel_and_run_modifiers_are_removed_without_rewriting_the_brief(self):
        for command, brief in (
                ("帮我执行 UI 自动化测试", ECHO), ("麻烦帮我跑一轮ui自动化测试", ECHO),
                ("请执行一次 UI 测试", LINK), ("重新跑一遍全流程测试", LINK),
                ("请帮我执行 API 自动化测试并生成测试报告", READ),
                ("请帮我再跑一次接口测试", READ), ("执行 Web UI 自动化测试", LINK),
                ("请执行 UI 和 API 自动化测试", ECHO + "\n" + READ),
                ("全程测试", "点击登录按钮后进入首页。"),
                ("请跑一轮自动化测试", LINK + "不测试其他前置状态或异常分支。"),
                ("请帮我测试", "点击“示例”，页面显示“不执行测试”。"),
                ("请跑一次端到端自动化测试", LINK)):
            with self.subTest(command=command):
                self.assertEqual(self.f.brief(self.f.send(command + "，" + brief)), brief)
        self.assert_no_execution()

    def test_field_echo_continues_a_missing_brief_in_the_next_turn(self):
        for command in ("请帮我全程测试", "帮我执行 UI 自动化测试", "请帮我重新测试一遍当前的全量功能"):
            with self.subTest(command=command):
                first = self.f.send(command)
                self.assertIn("下一条消息", first["messages"][-1]["content"])
                self.assertEqual(self.f.brief(self.f.send(ECHO, first)), ECHO)
        self.assert_no_execution()

    def test_normalized_ui_request_can_be_reused_without_prior_authority(self):
        task = self.f.send("帮我执行 UI 自动化测试，" + ECHO)
        again = self.f.send("按刚才的需求重新跑一轮 UI 自动化测试", task)
        self.assertEqual(self.f.proposal(task), self.f.proposal(again))
        self.assert_no_execution()

    def test_quoted_and_non_executing_mentions_do_not_request_a_cycle(self):
        for command in (
                "帮我执行 UI 自动化测试，怎么做？", "如何执行 API 自动化测试？", "你能跑 UI 自动化测试吗？",
                "请问，帮我执行 UI 自动化测试", "帮我测试一下登录功能可以吗？",
                "想了解，执行 UI 自动化测试", "请运行 UI 自动化测试，先不执行实际测试",
                "帮我执行 UI 自动化测试，先不要执行任何用例",
                "请不要执行 UI 自动化测试", "先别运行自动化测试，" + ECHO,
                "帮我执行 UI 自动化测试，先不要执行 UI 自动化测试",
                "请执行 UI 自动化测试，但只生成用例", "只设计自动化用例，帮我执行 UI 自动化测试",
                "请帮我设计 UI 自动化测试用例", "麻烦写一个自动化测试脚本", "测试登录页面的方法有哪些？",
                "UI 自动化测试报告", "请问 UI 自动化测试进度", "全程测试进度怎么样了？",
                "示例：\n帮我执行 UI 自动化测试，" + ECHO, "提示词：\n请执行自动化测试",
                "测试方案，文案为“开始，帮我执行 UI 自动化测试，登录页”。",
                "~~~\n帮我执行 UI 自动化测试\n~~~", "分析以下需求，\n只需生成自动化测试用例。",
                "前面这条需求只是示例，请执行 UI 自动化测试"):
            with self.subTest(command=command):
                self.assertFalse(agent_proposal.requested(store.Inputs(message=command)))
        self.assertFalse(agent_proposal.requested(store.Inputs(message="请评审", document_text="请执行 UI 自动化测试")))

    def test_declines_and_questions_survive_explicit_mode_and_followup(self):
        initial = self.f.send("帮我全程测试")
        for text in ("请执行 UI 自动化测试，怎么做？", "请执行 UI 自动化测试，先别实际运行，" + ECHO,
                     "示例：\n帮我执行 UI 自动化测试，" + ECHO):
            with self.subTest(text=text):
                reply = self.f.send(text, intent="delegate")["messages"][-1]
                self.assertNotIn("test_proposal", reply)
                with self.f.ws.transaction() as db:
                    command = store.Message(message=text, revision=initial["revision"])
                    self.assertFalse(agent_proposal.continuation(db, initial, command))
        self.assert_no_execution()

    def test_confirmation_is_separate_and_credential_checks_are_not_bypassed(self):
        with self.assertRaisesRegex(Conflict, "授权区"):
            self.f.send("帮我执行 UI 自动化测试，https://example.invalid/login，" + ECHO)
        initial = self.f.send("帮我执行 UI 自动化测试")
        with self.assertRaisesRegex(Conflict, "授权区"):
            self.f.send("密码：sample，" + ECHO, initial)
        with self.f.ws.transaction() as db:
            for text in ("请先不要执行 UI 自动化测试，" + ECHO, "只设计测试用例，" + ECHO,
                         "请问，" + ECHO, "示例：\n" + ECHO, "解释一下，" + ECHO):
                with self.subTest(text=text):
                    command = store.Message(message=text, revision=initial["revision"])
                    self.assertFalse(agent_proposal.continuation(db, initial, command))
        self.assert_no_execution()
