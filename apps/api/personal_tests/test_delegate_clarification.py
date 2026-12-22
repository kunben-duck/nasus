"""Escalate real ambiguities, resume old tasks, and verify a single HTML request end to end."""
from copy import deepcopy
from http.server import ThreadingHTTPServer
from threading import Thread
import unittest
from unittest.mock import patch

from apps.api.app.personal import (agent_service, agent_store, cycle_quality, cycle_runner, cycle_store as store, delegate_checks,
                                    delegate_html, delegate_store, provider)
from apps.api.app.personal.storage import Conflict, new_id
from apps.api.personal_tests import test_cycle_html, test_delegate_flow as fixture


class ClarificationTests(unittest.TestCase):
    def setUp(self):
        self.f = f = fixture.DelegationTests()
        self.addCleanup(f.doCleanups)
        f.setUp()

    def test_operational_questions_do_not_hold_up_a_complete_contract(self):
        f = self.f
        def ask(phase, user, data):
            if phase == "analysis":
                data["questions"] = ["请提供测试环境的基址？", "测试报告需要什么格式？"]
            elif phase == "planning":
                data["questions"] = ["请提供基址？"]
            elif phase == "review":
                data["issues"] = ["报告是否有固定格式？"]
        f.hook = ask
        f.start()
        d = f.run_once("awaiting_signoff")
        self.assertEqual(len(d["delegation"]["repairs"]), 2)
        self.assertFalse(d["delegation"]["questions"])
        f.visit.assert_called_once()

    def test_repeated_field_question_is_answered_only_by_matching_evidence(self):
        f = self.f
        question = "请确认返回字段。"
        def ask(phase, user, data):
            if phase == "analysis":
                data["questions"] = [question]
            if phase in ("analysis", "planning", "review") and "\n" in user["requirement"]:
                self.assertEqual(user["clarifications"][-1]["questions"], [question])
                self.assertNotIn(question, user["requirement"])
        f.hook = ask
        f.start()
        f.run_once("blocked")
        f.action("clarify", note="是")
        d = f.run_once("blocked")
        self.assertIn("之前的回答", d["delegation"]["issue"])
        with self.assertRaisesRegex(Conflict, "相同回答"):
            f.action("clarify", note="是")
        f.visit.assert_not_called()
        f.action("clarify", note="返回字段为 available。")
        current = f.run_once("awaiting_signoff")
        self.assertEqual(current["delegation"]["clarifications"][-1],
                         dict(stage="analysis", questions=[question], answer="返回字段为 available。"))
        f.visit.assert_called_once()

    def test_unresolved_business_question_and_mixed_questions_still_block(self):
        f = self.f
        question = "失败时返回哪个状态码？"
        mixed = "请提供基址以及失败时的业务规则？"
        def ask(phase, user, data):
            if phase == "analysis":
                data.update(questions=[question, question, "请提供基址？", mixed])
        f.hook = ask
        f.start()
        f.run_once("blocked")
        f.action("clarify", note="默认就行，直接执行")
        current = f.run_once("blocked")
        self.assertEqual(current["delegation"]["questions"], [question, mixed])
        with self.assertRaises(Conflict):
            f.action("continue_design")
        f.visit.assert_not_called()

    def test_later_correction_and_different_field_case_cannot_be_dismissed(self):
        f = self.f
        questions = ["请确认返回字段。", "字段 SKU 应返回什么？", "字段 sku 应返回什么？"]
        def ask(phase, user, data):
            if phase == "analysis":
                data.update(questions=questions)
        f.hook = ask
        f.start()
        self.assertEqual(f.run_once("blocked")["delegation"]["questions"], questions)
        f.action("clarify", note="返回字段为 available。")
        self.assertEqual(f.run_once("blocked")["delegation"]["questions"], questions[1:])
        f.action("clarify", note="返回字段为 AVAILABLE。")
        self.assertEqual(f.run_once("blocked")["delegation"]["questions"], questions)
        f.visit.assert_not_called()

    def test_write_permission_is_not_a_business_question(self):
        source = 'POST /items，JSON 请求体 {"name":"a"}，返回 HTTP 201。'
        row = dict(source=source, content=dict(title="创建", precondition="", steps=[
            dict(action='POST /items，JSON 请求体 {"name":"a"}', expected="HTTP 201")]))
        cycle = dict(delegation=dict(requirement=source, answers=["允许写入"]), allow_writes=False)
        with self.assertRaisesRegex(Conflict, "写入授权") as error:
            delegate_checks.compile_case(self.f.ws, cycle, row, lambda text: None)
        self.assertNotIsInstance(error.exception, delegate_checks.NeedsInput)


BRIEF = "全程测试本机页面的只读可用性：仅对根路径 / 发起 GET，预期 HTTP 200 且返回 HTML。只读，不登录、不写入、不访问其他路径或主机。"


class AnonymousAvailabilityTests(unittest.TestCase):
    def setUp(self):
        self.server = server = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), test_cycle_html.Handler))
        Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
        self.addCleanup(server.shutdown)
        self.url = f"http://127.0.0.1:{server.server_port}"
        server.calls = []
        server.response = 200, "TeXt/HtMl; charset=utf-8", b'<!doctype html><HTML data-user="private"><body>private'
        evaluate = cycle_runner._evaluate
        self.f = f = fixture.DelegationTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.enterContext(patch.object(cycle_runner, "_evaluate", evaluate))
        self.external = self.enterContext(patch.object(provider, "post_chat", side_effect=AssertionError("model I/O")))
        self.set_brief(BRIEF)

    def set_brief(self, text):
        with self.f.ws.transaction(write=True) as db:
            db.execute("UPDATE designs SET requirement=? WHERE id='req'", (text,))

    def test_new_cycle_is_local_and_does_not_need_clarification(self):
        self.f.start(url=self.url)
        d = self.f.run_once("awaiting_signoff")
        self.assertEqual([(m, p) for m, p, _ in self.server.calls], [("GET", "/")])
        self.assertEqual(d["delegation"]["answers"], [])
        self.assertEqual(d["delegation"]["stage"], "execution")
        self.assertEqual(len(d["cases"]), 1)
        report = d["runs"][0]["report"]
        self.assertEqual(report["coverage"][0]["status"], "passed")
        self.assertIn("text/html", report["markdown"])
        self.assertNotIn("private", report["markdown"])
        self.external.assert_not_called()
        with self.assertRaises(Conflict):
            self.f.action("continue_design")

    def test_plain_chat_to_first_report_without_external_questions(self):
        f = self.f
        agent = agent_service.AgentService(f.ws)
        command = agent_store.Start(project="配送", message=BRIEF.replace("本机页面", "本机 Delivery 页面"))
        receipt = agent.dispatch(new_id(), command, project=f.pid)
        with f.ws.transaction() as db:
            pin = agent_store.detail(db, receipt["id"])["messages"][-1]["test_proposal"]
        self.assertFalse(self.server.calls)
        f.start(url=self.url, chat=dict(task_id=receipt["id"], turn_id=receipt["turn_id"]), **pin)
        f.run_once("awaiting_signoff")
        with f.ws.transaction() as db:
            response = agent_store.detail(db, receipt["id"])["messages"][-1]
        self.assertIn("通过 1/1", response["content"])
        self.assertEqual(response["test_proposal"]["cycle_id"], f.id)
        self.assertEqual(len(self.server.calls), 1)
        self.external.assert_not_called()

    def test_prior_blocked_task_continues_once_and_report_revalidates_the_full_contract(self):
        f = self.f
        f.start(url=self.url)
        answers = [f"基址为 {self.url}/，使用 HTTP。仅对根路径 / 发起 GET。预期状态码 200，响应 Content-Type 包含 text/html。",
                   "禁止自动跟随重定向；3xx 不通过，不再请求其他 URL。响应体大小写不敏感地包含 <html 即合格。",
                   "按声明的 charset 解码，未声明则用 UTF-8；解码失败记为未通过。响应片段最多 200 个字符。",
                   "超时设为 5 秒，超时记未通过，不重试。"]
        with f.ws.transaction(write=True) as db:
            old = store.get(db, f.pid, f.id)
            old["delegation"].update(answers=answers)
            delegate_store.block(db, old, "旧评估", questions=["报告样式需要固定吗？"])
        ready = f.read()
        self.assertTrue(ready["delegation"]["can_continue"])
        self.assertFalse(self.server.calls)
        command = store.Action(revision=ready["revision"], action="continue_design")
        key = new_id()
        for _ in range(2):
            f.service.dispatch(f.pid, command, key, f.id)
        with self.assertRaises(Conflict):
            f.service.dispatch(f.pid, command, new_id(), f.id)
        d = f.run_once("awaiting_signoff")
        self.assertEqual(d["runs"][0]["id"], old["runs"][0]["id"])
        self.assertEqual(d["delegation"]["answers"], answers)
        self.assertTrue(d["runs"][0]["report"]["eligible"])
        self.assertEqual(len(self.server.calls), 1)
        self.external.assert_not_called()
        for target in ("step", "brief"):
            changed = deepcopy(d)
            if target == "step":
                changed["cases"][0]["steps"][0].pop("html")
            else:
                changed["delegation"]["answers"].append("页面标题必须显示配送")
            report = cycle_quality.make_report(changed, changed["runs"][0])
            self.assertFalse(report["eligible"])
            self.assertEqual(report["coverage"][0]["status"], "unverified")

    def test_redirect_fails_without_login_or_secondary_request(self):
        self.set_brief("GET /index 返回 HTTP 200，Content-Type 为 text/html，正文包含 <html。")
        self.server.response = 302, "text/html", b"<html>"
        self.f.start(url=self.url + "/index")
        d = self.f.run_once("waiting_fix")
        self.assertEqual(len(self.server.calls), 1)
        self.assertFalse(d["runs"][0]["report"]["eligible"])
        self.assertIn("HTTP 302", d["runs"][0]["report"]["markdown"])

    def test_incompatible_html_target_cannot_downgrade_to_ui_or_be_overridden_in_text(self):
        self.f.start(url=self.url + "/another")
        d = self.f.run_once("blocked")
        self.assertTrue(d["delegation"]["requires_new_cycle"])
        self.assertNotIn("can_continue", d["delegation"])
        for action in ("continue_design", "clarify", "retry"):
            with self.assertRaisesRegex(Conflict, "入口不一致"):
                self.f.action(action, note="确认")
        self.external.assert_not_called()
        self.assertFalse(self.server.calls)

    def test_only_fully_recognized_scope_is_eligible(self):
        self.f.start(url=self.url)
        base = self.f.read()
        self.assertTrue(delegate_html.probe(base))
        for extra in ["还需要检查标题", "禁止 GET /", "只允许 POST", "改为 HTTP 404", "不必检查响应体",
                      "超时 9 秒", "基址为 http://127.0.0.1:99/", "点击登录", "GET /other 返回 HTTP 200"]:
            with self.subTest(extra=extra):
                copy = deepcopy(base)
                copy["delegation"]["answers"] = [extra]
                self.assertIsNone(delegate_html.probe(copy))
        for brief in ["不要 GET / 返回 HTTP 200 且返回 HTML", "示例：GET / 返回 HTTP 200 且返回 HTML",
                      "GET / HTTP 200", "GET / 返回 HTTP 200 且返回 HTML 且标题为首页", "页面应当返回 HTML"]:
            with self.subTest(brief=brief):
                copy = deepcopy(base)
                copy["delegation"]["requirement"] = brief
                self.assertIsNone(delegate_html.probe(copy))
        for options in [dict(entry_path="/x"), dict(login_required=True), dict(build_path="/version"),
                        dict(origin="https://example.org"), dict(authorized=False)]:
            self.assertIsNone(delegate_html.probe(base | options))
        self.assertFalse(self.server.calls)

    def test_same_line_options_and_case_sensitive_paths(self):
        self.set_brief("GET /Shop 返回 HTTP 200 和 HTML，超时 5 秒，不重试。")
        self.f.start(url=self.url + "/Shop")
        base = self.f.read()
        self.assertIsNotNone(delegate_html.probe(base))
        base["delegation"]["answers"] = ["只请求一次 GET /shop。"]
        self.assertIsNone(delegate_html.probe(base))
