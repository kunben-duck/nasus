"""Delegated analysis, planning, generation and independent review use no external model."""
import json
import unittest
from unittest.mock import patch

from apps.api.app.personal import cycle_intent, delegate_model as model, node_output, provider


RULE = '在城市输入框输入“上海”，点击“查询”按钮，页面显示“可配送”。'
POINT = dict(title="配送查询", source=RULE)
CASE = dict(title="同城配送", precondition="", steps=[
    dict(action="在城市输入框输入“上海”，点击“查询”按钮", expected="页面显示“可配送”")])
ROW = dict(point=POINT["title"], source=RULE, content=CASE)
QUALITY = dict(summary="页面反馈可验证", risks=["城市名称需准确匹配"], questions=[], criteria=[RULE])
PLAN = dict(questions=[], points=[POINT], reuse=[], revisions=[])


class DelegateModelTests(unittest.TestCase):
    def setUp(self):
        config = provider.ModelConfig(name="本地验证", model="offline", url="https://model.invalid/v1")
        self.args = (config, "secret-test-key")
        self.events = []
        recorder = node_output.Recorder("analysis", lambda **event: self.events.append(event))
        recorder.protect(self.args[1])
        self.enterContext(recorder.bind())
        self.send = self.enterContext(patch("apps.api.app.personal.agent_model.post_chat", side_effect=self.reply))

    def reply(self, url, key, body):
        self.assertTrue({"max_tokens", "max_completion_tokens", "max_output_tokens"}.isdisjoint(body))
        self.assertNotIn("tools", body)
        self.assertNotIn("tool_choice", body)
        self.assertTrue(body["stream"])
        self.assertEqual(body["response_format"], {"type": "json_object"})
        self.assertNotIn(self.args[1], str(body))
        self.system, self.data = [message["content"] for message in body["messages"]]
        self.data = json.loads(self.data)
        node_output.delta("never-stream-raw-json")
        message = dict(role="assistant", content=json.dumps(self.result, ensure_ascii=False))
        return dict(choices=[dict(message=message, finish_reason="stop")])

    def test_analysis_batch_review_and_controlled_ui_compilation(self):
        self.result = QUALITY
        quality = model.quality(*self.args, RULE)
        self.assertEqual(quality, QUALITY)
        self.assertEqual(self.data, {"requirement": RULE})
        self.result = PLAN
        context = dict(quality=quality, code="2 条路由", target="private-url")
        plan = model.plan(*self.args, RULE, [], context)
        self.assertEqual(self.data["context"], {"quality": quality, "code": "2 条路由"})
        self.result = {"items": [dict(number=1, cases=[CASE])]}
        groups = model.generate(*self.args, plan["points"], {"requirement": RULE, "origin": "private-url"})
        self.assertNotIn("origin", self.data["context"])
        self.assertIn("相对路径", self.system)
        self.assertIn("控件", self.system)
        steps = cycle_intent.plan(groups[0][0], "/app")
        self.assertEqual([s["action"] for s in steps], ["open", "fill", "click", "expect_text"])
        self.result = {"summary": "可覆盖", "issues": []}
        self.assertEqual(model.review(*self.args, RULE, [dict(ROW, case_id="local-id", detail="private")]),
                         self.result)
        self.assertEqual(self.data, {"requirement": RULE, "cases": [ROW]})
        self.assertEqual(self.send.call_count, 4)
        self.assertEqual([e["text"] for e in self.events], [
            "正在分析需求并提取验收条件", "正在规划测试点", "正在生成测试用例", "正在复核测试用例的覆盖范围"])
        self.assertTrue(all(e["kind"] == "progress" for e in self.events))
        self.assertNotIn("never-stream-raw-json", str(self.events))
        self.assertNotIn(RULE, str(self.events))

    def test_unresolved_quality_question_and_review_objections_are_preserved(self):
        self.result = dict(QUALITY, criteria=[], questions=["查询后应该显示什么？"])
        self.assertEqual(model.quality(*self.args, "查询配送"), self.result)
        self.result = dict(summary="存在缺口", issues=["缺少不可配送地区场景"])
        self.assertEqual(model.review(*self.args, RULE, [ROW]), self.result)

    def test_explicit_api_example_survives_generation_and_source_check(self):
        from apps.api.app.personal import delegate_http
        step = dict(action="GET /items/42", expected='HTTP 200，data.name = "x"')
        point = dict(title="商品名称", source=step["action"] + "，" + step["expected"])
        self.result = {"items": [dict(number=1, cases=[dict(title="商品名称", precondition="", steps=[step])])]}
        [[content]] = model.generate(*self.args, [point], {"requirement": point["source"]})
        [request] = delegate_http.plan(content, point["source"])
        self.assertEqual((request["method"], request["status"], request["field"], request["expected"]),
                         ("GET", 200, "data.name", "x"))

    def test_quality_cannot_reverse_negation_invent_sources_or_omit_everything(self):
        for source in ("页面显示成功", "可配送", ""):
            with self.subTest(source=source), self.assertRaises(provider.ModelError):
                self.result = dict(QUALITY, criteria=[source] if source else [])
                model.quality(*self.args, "页面显示不可配送")

    def test_only_supported_confirmed_history_can_be_reused(self):
        saved = dict(case_id="A", confirmed=True, revision=2, content=CASE, local_only="path")
        history = [saved, dict(saved, case_id="B", confirmed=False)]
        item = dict(case_id="A", reason="相同", source=RULE)
        self.result = dict(PLAN, points=[], reuse=[item])
        self.assertEqual(model.plan(*self.args, RULE, history, {}), self.result)
        self.assertEqual([row["case_id"] for row in self.data["history"]], ["A"])
        self.assertNotIn("local_only", self.data["history"][0])
        for change in (dict(case_id="B"), dict(source=None), dict(source="点击“查询”按钮")):
            with self.subTest(change=change), self.assertRaises(provider.ModelError):
                self.result = dict(PLAN, points=[], reuse=[item | change])
                model.plan(*self.args, RULE, history, {})

    def test_invalid_summary_and_unauthorized_decisions_cannot_be_used_as_review(self):
        for result in ({"summary": "请确认"}, dict(summary="误签署", issues=[], sign=True),
                       dict(summary="private", issues="[]"), dict(summary=self.args[1], issues=[]),
                       dict(summary="<think>hidden</think>可用", issues=[])):
            self.result = result
            with self.subTest(result=result), self.assertRaises(provider.ModelError) as exc:
                model.review(*self.args, RULE, [ROW])
            self.assertNotIn("private", str(exc.exception))
            self.assertNotIn(self.args[1], str(exc.exception))
        self.send.reset_mock()
        with self.assertRaises(provider.ModelError):
            model.review(*self.args, RULE, [])
        self.send.assert_not_called()

    def test_tool_requests_rejected_and_unknown_model_response_never_retried(self):
        self.send.side_effect = None
        tool = dict(id="x", type="function", function=dict(name="unrelated", arguments="{}"))
        self.send.return_value = dict(choices=[dict(message=dict(role="assistant", tool_calls=[tool],
                                                               content=json.dumps(QUALITY)))])
        with self.assertRaises(provider.ModelError):
            model.quality(*self.args, RULE)
        self.send.reset_mock()
        self.send.side_effect = provider.ModelError("结果未知", unknown=True)
        with self.assertRaises(provider.ModelError) as exc:
            model.quality(*self.args, RULE)
        self.assertTrue(exc.exception.unknown)
        self.send.assert_called_once()
