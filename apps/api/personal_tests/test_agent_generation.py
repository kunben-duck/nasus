"""Offline generator tests, including the real Chat Completions adapter and ledger hook."""
import json
import socket
import unittest
from contextlib import contextmanager
from unittest.mock import patch

import httpx

from apps.api.app.personal import agent_generation as generation, provider
from apps.api.app.personal.agent_signals import AgentPause


def case(title="保存结果", action="点击保存", expected="显示成功"):
    return {"title": title, "precondition": "", "steps": [{"action": action, "expected": expected}]}


def historical(cid, content, confirmed=True):
    return {"case_id": cid, "revision": 3, "confirmed": confirmed, "content": content, "bound": False}


def proposal(**changes):
    return {"questions": [], "points": [], "reuse": [], "revisions": []} | changes


def item(number, *cases):
    return {"number": number, "cases": list(cases)}


SAVE = {"title": "保存反馈", "source": "点击保存后显示成功"}
EXIT = {"title": "退出反馈", "source": "点击退出后显示登录页"}
LOGOUT = case("退出", "点击退出", "显示登录页")
REUSE = {"case_id": "a", "reason": "已覆盖退出行为"}
REVISION = {"case_id": "b", "reason": "保存提示变更", "source": SAVE["source"], "content": case()}


class GeneratorTests(unittest.TestCase):
    def setUp(self):
        self.config = provider.ModelConfig(name="JSON only", model="json-only", url="https://models.invalid/v1")
        self.history = [historical("a", LOGOUT, False), historical("b", case(expected="显示已提交"))]
        self.requests = []
        self.entries = []
        self.charges = []
        self.replay = None
        self.dns = self.enterContext(patch.object(socket, "getaddrinfo", return_value=[
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443))]))
        self.enterContext(patch.object(httpx.HTTPTransport, "handle_request",
                                       lambda transport, request: self.respond(request)))

    def respond(self, request):
        self.requests.append(json.loads(request.content))
        if isinstance(self.response, Exception):
            raise self.response
        content = self.response if isinstance(self.response, str) else json.dumps(self.response)
        return httpx.Response(200, json={
            "choices": [{"message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
            "model": "served", "usage": {"total_tokens": 47},
        })

    @contextmanager
    def meter(self, role, body):
        self.entries.append((role, body))

        def settle(usage, served):
            self.charges.append((usage, served))
            self.saved = {"choices": settle.response["choices"]}

        settle.replay = self.replay
        yield settle

    def plan(self, response, **changes):
        self.response = response
        args = {"requirement": SAVE["source"] + "。支持删除。", "question": "", "answer": "",
                "history": [], "context": {}}
        return generation.plan(self.config, "offline", self.meter, **(args | changes))

    def generate(self, items, points=None, **context):
        self.response = {"items": items}
        return generation.generate(self.config, "offline", self.meter,
                                   points=[SAVE] if points is None else points, context=context)

    def test_partial_clarification_json_only_and_replay(self):
        partial = proposal(points=[SAVE], questions=["删除后显示什么？"])
        self.assertEqual(self.plan(partial), partial)
        self.assertEqual(self.entries, [("generator", self.requests[0])])
        body = self.requests[0]
        self.assertEqual(body["model"], self.config.model)
        self.assertEqual(body["response_format"], {"type": "json_object"})
        self.assertNotIn("tools", body)
        self.assertNotIn("tool_choice", body)
        self.assertNotIn("offline", str(body))
        self.replay = self.saved
        self.dns.side_effect = AssertionError("must not resolve on replay")
        self.assertEqual(self.plan(None), partial)
        self.assertEqual(self.entries[0], self.entries[1])
        self.assertEqual(self.charges, [({"total_tokens": 47}, "served")])
        self.assertEqual(len(self.requests), 1)

    def test_follow_up_only_answers_current_question(self):
        answer = "显示已删除"
        question = "删除后显示什么？"
        response = proposal(points=[{"title": "删除反馈", "source": answer}])
        self.assertEqual(self.plan(response, question=question, answer=answer), response)
        system, user = self.requests[0]["messages"]
        self.assertIn("只处理 question", system["content"])
        self.assertEqual(json.loads(user["content"])["question"], question)
        self.assertEqual(json.loads(user["content"])["answer"], answer)

    def test_unbound_reuse_and_confirmed_conflict_are_only_proposals(self):
        response = proposal(reuse=[REUSE], revisions=[REVISION])
        requirement = SAVE["source"] + "。" + EXIT["source"]
        result = self.plan(response, requirement=requirement, history=self.history)
        self.assertEqual(result, response)
        self.assertEqual(self.history[1]["content"], case(expected="显示已提交"))
        data = json.loads(self.requests[0]["messages"][1]["content"])
        self.assertEqual([c["case_id"] for c in data["history"]], ["a", "b"])
        self.assertEqual(data["revisable_ids"], ["b"])
        self.assertTrue(data["history"][1]["confirmed"])
        self.assertEqual(data["history"][1]["revision"], 3)

    def test_invalid_json_and_decisions_are_metered_and_safe(self):
        for bad in [
            "private-invalid-json", proposal(), proposal(extra="private-invalid"),
            proposal(points=[SAVE, SAVE]), proposal(questions=["问题", " 问题 "]),
            proposal(reuse=[REUSE, REUSE]), proposal(reuse=[REUSE | {"case_id": "not-present"}]),
            proposal(reuse=[REUSE | {"case_id": "b"}], revisions=[REVISION]),
            proposal(revisions=[REVISION | {"content": case(expected="显示已提交")}]),
            proposal(revisions=[REVISION | {"content": case(action="点击登录")}]),
            proposal(revisions=[REVISION | {"content": case(expected="private-invalid")}]),
            proposal(revisions=[REVISION | {"content": case() | {"confirmed": True}}]),
        ]:
            with self.subTest(bad=bad), self.assertRaises(provider.ModelError) as error:
                self.plan(bad, history=self.history)
            self.assertNotIn("private-invalid", str(error.exception))
            self.assertFalse(error.exception.unknown)
        self.assertEqual(len(self.requests), 12)
        self.assertEqual(self.charges, [({"total_tokens": 47}, "served")] * 12)

    def test_reports_questions_and_history_are_not_requirements(self):
        for source in ("删除后显示什么", "显示已提交", "显示回收站", "保存后提示成功"):
            with self.subTest(source=source), self.assertRaisesRegex(provider.ModelError, "原文"):
                self.plan(proposal(points=[SAVE | {"source": source}]), history=self.history,
                          question="删除后显示什么？", answer="还不明确", context={"report": "显示回收站"})
        with self.assertRaisesRegex(provider.ModelError, "原文"):
            self.plan(proposal(revisions=[REVISION | {"source": "报告显示成功"}]),
                      history=self.history, context={"report": "报告显示成功"})

    def test_review_flags_future_preconditions_and_skipped_verification(self):
        from apps.api.app.personal.case_quality import review_issues
        data = case(action="保存后打开新链接", expected="显示新标题")
        data["precondition"] = "已获得该文章的新链接"
        self.assertIn("前置条件", review_issues(data)[0])
        data["precondition"] = "已获得该文章的原链接"
        self.assertEqual(review_issues(data), [])
        self.assertIn("回读", review_issues(case(expected="提示过长且不保存"))[0])
        self.assertEqual(review_issues(case(action="保存并重新打开详情", expected="提示过长且不保存")), [])

    def test_incomplete_revision_not_published_as_reuse(self):
        with self.assertRaisesRegex(provider.ModelError, "缺少完整用例内容"):
            self.plan(proposal(revisions=[REUSE]), history=self.history)

    def test_boundary_rejection_requires_both_message_and_no_write(self):
        rule = "标题设置为 81 个汉字并保存后，提示超长且不保存。"
        with self.assertRaisesRegex(provider.ModelError, "遗漏并列"):
            self.generate([item(1, case(expected="提示超长"))], [SAVE | {"source": rule}])
        data = json.loads(self.requests[0]["messages"][1]["content"])
        self.assertEqual(data["points"][0]["result_quote"], "提示超长且不保存")
        correct = case(expected="提示超长且不保存")
        self.assertEqual(self.generate([item(1, correct)], [SAVE | {"source": rule}]), [[correct]])

    def test_group_write_with_delayed_readback(self):
        expected = "刷新后显示新标题"
        content = case(action="修改标题并保存", expected=expected)
        content["steps"].append({"action": "刷新页面", "expected": expected})
        result = self.generate([item(1, content)], [SAVE | {"source": expected}])
        self.assertEqual(result[0][0]["steps"], [{"action": "修改标题并保存；刷新页面", "expected": expected}])
        content["steps"][1]["action"] = "通过保存后返回的新链接刷新详情页"
        result = self.generate([item(1, content)], [SAVE | {"source": expected}])
        self.assertEqual(len(result[0][0]["steps"]), 1)
        content["steps"][1]["action"] = "刷新页面并再次保存"
        result = self.generate([item(1, content)], [SAVE | {"source": expected}])
        self.assertEqual(len(result[0][0]["steps"]), 2)

    def test_cannot_remove_a_negation_from_either_source_or_expected(self):
        source = "点击保存后不发送通知"
        with self.assertRaisesRegex(provider.ModelError, "原文"):
            self.plan(proposal(points=[SAVE | {"source": "发送通知"}]), requirement=source)
        with self.assertRaisesRegex(provider.ModelError, "原文"):
            self.generate([item(1, case(expected="发送通知"))], [SAVE | {"source": source}])
        positive = case(expected="不发送通知")
        self.assertEqual(self.generate([item(1, positive)], [SAVE | {"source": source}]), [[positive]])

    def test_unconfirmed_conflict_and_duplicate_scenario_cannot_be_adopted(self):
        unconfirmed = historical("b", case(expected="旧预期"), False)
        with self.assertRaisesRegex(provider.ModelError, "已确认"):
            self.plan(proposal(revisions=[REVISION]), history=[unconfirmed])
        with self.assertRaisesRegex(provider.ModelError, "重复"):
            self.plan(proposal(reuse=[REUSE, REUSE | {"case_id": "x"}]), requirement=EXIT["source"],
                      history=[self.history[0], historical("x", LOGOUT | {"title": "其他标题"})])

    def test_revision_retains_unchanged_step_without_importing_old_expectations(self):
        original = case(expected="旧提示")
        original["steps"].insert(0, {"action": "打开编辑器", "expected": "显示编辑页"})
        changed = case()
        changed["steps"].insert(0, original["steps"][0])
        suggestion = proposal(revisions=[REVISION | {"content": changed}])
        self.assertEqual(self.plan(suggestion, history=[historical("b", original)]), suggestion)

    def test_revision_cannot_also_create_a_new_point_or_change_test_input(self):
        with self.assertRaisesRegex(provider.ModelError, "新增和修订"):
            self.plan(proposal(points=[SAVE], revisions=[REVISION]), history=self.history)
        original = historical("b", case(action="输入 A", expected="旧提示"))
        changed = REVISION | {"content": case(action="输入 a")}
        with self.assertRaisesRegex(provider.ModelError, "操作"):
            self.plan(proposal(revisions=[changed]), history=[original])

    def test_numbered_batch_is_ordered_and_replayable(self):
        third = {"title": "删除", "source": "删除后提示已删除"}
        delete = case("删除成功", "删除", "提示已删除")
        items = [item(3, delete), item(1, case()), item(2, LOGOUT)]
        points = [SAVE | {"id": "p1"}, EXIT, third]
        context = {"report": {"summary": "仅作背景"}, "requirement": "共享原文"}
        expected = [[case()], [LOGOUT], [delete]]
        self.assertEqual(self.generate(items, points, **context), expected)
        data = json.loads(self.requests[0]["messages"][1]["content"])
        self.assertEqual([p["number"] for p in data["points"]], [1, 2, 3])
        self.assertEqual(data["context"], context)
        self.replay = self.saved
        self.assertEqual(self.generate([], points, **context), expected)
        self.assertEqual(len(self.requests), 1)
        self.assertEqual(len(self.charges), 1)
        self.assertEqual(self.entries, [("generator", self.requests[0])] * 2)

    def test_bad_batch_input_does_not_call_model(self):
        for points in ([], [SAVE] * 4, [SAVE, SAVE], [{"title": "缺依据"}]):
            with self.subTest(points=points), self.assertRaises(provider.ModelError):
                self.generate([], points)
        self.assertFalse(self.entries)
        self.assertFalse(self.requests)

    def test_batch_requires_exact_coverage_and_valid_cases(self):
        for items in [
            [item(1, case())], [item(1, case()), item(1, LOGOUT)],
            [item(1, case()), item(3, LOGOUT)], [item(1, case()), item(2)],
            [item(1, case()), item(2, LOGOUT | {"steps": []})],
            [item(1, case()), item(2, LOGOUT | {"title": case()["title"]})],
            [item(1, case()), item(2, case("另一个标题"))],
            [item(1, case()), item(2, LOGOUT | {"expected": "额外字段"})],
            [item(1, case(expected="显示登录页")), item(2, LOGOUT)],
        ]:
            with self.subTest(items=items), self.assertRaises(provider.ModelError):
                self.generate(items, [SAVE, EXIT], report="显示登录页")
        self.assertEqual(len(self.charges), 9)

    def test_renaming_a_historical_scenario_cannot_create_another_case(self):
        for confirmed, expected in [(True, "显示旧结果"), (False, "显示成功")]:
            history = [historical("b", case(expected=expected), confirmed)]
            with self.assertRaisesRegex(provider.ModelError, "修订"):
                self.generate([item(1, case("新标题"))], history=history)
        self.assertEqual(len(self.charges), 2)

    def test_pause_and_unknown_are_not_wrapped_or_retried(self):
        pause = AgentPause("budget", "budget")
        with patch.object(self, "meter", side_effect=pause), self.assertRaises(AgentPause) as error:
            self.plan(proposal(points=[SAVE]))
        self.assertIs(error.exception, pause)
        self.assertFalse(self.requests)
        with self.assertRaises(provider.ModelError) as error:
            self.plan(httpx.ReadTimeout("private-error"))
        self.assertTrue(error.exception.unknown)
        self.assertNotIn("private-error", str(error.exception))
        self.assertEqual(len(self.requests), 1)
        self.assertFalse(self.charges)
