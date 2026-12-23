"""Delegated analysis, planning, generation and independent review use no external model."""
import json
import unittest
from unittest.mock import patch

from apps.api.app.personal import agent_generation, cycle_intent, delegate_model as model, node_output, provider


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
        self.assertTrue(self.events)
        self.assertTrue(all(e["kind"] == "progress" for e in self.events))
        self.assertNotIn("never-stream-raw-json", str(self.events))
        self.assertNotIn(RULE, str(self.events))

    def test_unresolved_quality_question_and_review_objections_are_preserved(self):
        self.result = dict(QUALITY, criteria=[], questions=["查询后应该显示什么？"])
        self.assertEqual(model.quality(*self.args, "查询配送"), self.result)
        self.result = dict(summary="存在缺口", issues=["缺少不可配送地区场景"])
        self.assertEqual(model.review(*self.args, RULE, [ROW]), self.result)

    def test_clarifications_link_answers_across_stages_without_replacing_the_full_brief(self):
        answer = "本轮只查询上海。"
        brief = RULE + "\n" + answer
        history = [dict(stage="planning", questions=["是否还需要其他城市？"], answer=answer)]
        for call, args, reply in (
            (model.quality, (brief,), QUALITY),
            (model.plan, (brief, [], {}), PLAN),
            (model.review, (brief, [ROW]), dict(summary="仅核对明示需求", issues=[])),
        ):
            with self.subTest(stage=call.__name__):
                self.result = reply
                result = call(*self.args, *args, clarifications=history, feedback="核对回复格式")
                self.assertEqual(result, reply)
                self.assertEqual(self.data["clarifications"], history)
                self.assertEqual(self.data["requirement"], brief)
                self.assertEqual(self.data["feedback"], "核对回复格式")
                self.assertNotIn(history[0]["questions"][0], self.system)
                self.assertIn("clarifications", self.system)
                self.assertIn("不要重复询问", self.system)
                self.assertIn("业务矛盾", self.system)
                self.assertIn("报告样式", self.system)
                self.assertNotIn("没说明越界结果则先提问", self.system)
                if call is model.plan:
                    self.assertNotIn("只处理 question", self.system)
                    self.assertEqual((self.data["question"], self.data["answer"]), ("", ""))
                    self.assertIn("逐条规划完整需求", self.system)

    def test_questions_and_auxiliary_history_cannot_supply_an_acceptance_condition(self):
        question = "点击“查询”按钮后页面显示“免运费”吗？"
        history = [dict(stage="review", questions=[question], answer="另外显示优惠金额")]
        for fragment in ("页面显示“免运费”", history[0]["answer"]):
            with self.subTest(fragment=fragment), self.assertRaises(provider.ModelError):
                self.result = dict(QUALITY, criteria=[fragment])
                model.quality(*self.args, RULE, clarifications=history)
            with self.subTest(fragment=fragment), self.assertRaises(provider.ModelError):
                self.result = dict(PLAN, points=[dict(POINT, source=fragment)])
                model.plan(*self.args, RULE, [], {}, clarifications=history)
        self.result = dict(QUALITY, criteria=[history[0]["answer"]])
        self.assertEqual(model.quality(*self.args, RULE + "\n" + history[0]["answer"],
                                       clarifications=history), self.result)

    def test_ordinary_design_still_uses_its_own_single_question_and_boundary_rules(self):
        self.result = PLAN
        agent_generation.plan(*self.args, None, requirement="支持查询配送。", history=[], context={},
                              question="如何查询？", answer=RULE)
        self.assertEqual(self.data["answer"], RULE)
        self.assertNotIn("clarifications", self.data)
        self.assertIn("只处理 question", self.system)
        self.assertIn("检查临界值和相邻值", self.system)
        self.assertNotIn("逐条规划完整需求", self.system)

    def test_history_is_bounded_and_does_not_forward_unrelated_fields_or_hidden_text(self):
        history = [dict(stage="analysis", questions=["核对" * 500] * 10, answer=f"第 {n} 次补充",
                        authorized=True, url="private-url") for n in range(12)]
        brief = RULE + "\n" + "\n".join(item["answer"] for item in history)
        self.result = QUALITY
        model.quality(*self.args, brief, clarifications=history)
        self.assertEqual(self.data["requirement"], brief)
        recent = self.data["clarifications"]
        self.assertEqual([r["answer"] for r in recent], [r["answer"] for r in history[-4:]])
        for item in recent:
            self.assertEqual(set(item), {"stage", "questions", "answer"})
            self.assertEqual(len(item["questions"]), 5)
            self.assertLessEqual(max(map(len, item["questions"])), 240)
        self.send.reset_mock()
        history[-1]["questions"] = [self.args[1]]
        with self.assertRaises(provider.ModelError):
            model.quality(*self.args, brief, clarifications=history)
        self.send.assert_not_called()

    def test_clarification_does_not_remove_a_remaining_business_conflict(self):
        history = [dict(stage="analysis", questions=["输入哪个城市？"], answer="上海")]
        brief = RULE + "\n上海\n上海应显示“不可配送”。"
        conflict = "上海有两种配送结果，哪一项有效？"
        self.result = dict(PLAN, questions=[conflict])
        self.assertEqual(model.plan(*self.args, brief, [], {}, clarifications=history), self.result)
        self.result = dict(summary="上海的预期矛盾", issues=[conflict])
        self.assertEqual(model.review(*self.args, brief, [ROW], clarifications=history), self.result)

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

    def test_reviewed_label_restores_original_for_reuse_and_revision_before_history_checks(self):
        label = "查询城市，确认配送范围。"
        context = dict(quality=QUALITY, reviewed_conditions=[dict(id="AC-001", index=0, statement=label)])
        saved = dict(case_id="A", confirmed=True, revision=2, content=CASE)
        ref = dict(case_id="A", reason="相同", source=label.replace("，", ","))
        self.result = dict(PLAN, points=[], reuse=[ref])
        self.assertEqual(model.plan(*self.args, RULE, [saved], context)["reuse"][0]["source"], RULE)
        old = dict(CASE, steps=[dict(CASE["steps"][0], expected="页面显示“不可配送”")])
        self.result = dict(PLAN, points=[], revisions=[dict(ref, content=CASE)])
        revised = model.plan(*self.args, RULE, [dict(saved, content=old)], context)
        self.assertEqual(revised["revisions"][0]["source"], RULE)
        self.result["revisions"][0]["content"] = dict(CASE, steps=[dict(CASE["steps"][0], action="点击“付款”")])
        with self.assertRaisesRegex(agent_generation.InvalidResult, "改变了原用例"):
            model.plan(*self.args, RULE, [dict(saved, content=old)], context)

    def test_ambiguous_labels_changed_values_and_invented_ids_do_not_bind(self):
        other = RULE.replace("上海", "北京")
        label = "查询“上海”后展示配送结果"
        context = dict(quality=dict(QUALITY, criteria=[RULE, other]),
                       reviewed_conditions=[dict(id="AC-001", index=0, statement=label),
                                            dict(id="AC-002", index=1, statement=label)])
        brief = RULE + "\n" + other
        for source in [label, label.replace("上海", "广州"), "AC-999", "AC-001、AC-002"]:
            self.result = dict(PLAN, points=[dict(POINT, source=source)])
            with self.subTest(source=source), self.assertRaises(agent_generation.InvalidResult):
                model.plan(*self.args, brief, [], context)
        self.result = dict(PLAN, points=[dict(POINT, source="AC-002")])
        self.assertEqual(model.plan(*self.args, brief, [], context)["points"][0]["source"], other)

    def test_planning_preserves_disjoint_verified_source_group(self):
        action, result = "点击“查询”按钮。", "页面显示“可配送”。"
        brief = action + "\n背景：旧系统只显示城市。\n" + result
        basis = action + "\n" + result
        label = "展示配送范围"
        context = dict(quality=dict(QUALITY, criteria=[basis]), evidence_groups=[basis],
                       reviewed_conditions=[dict(id="AC-001", index=0, statement=label)])
        for source in (label, "AC-001", action + " " + result):
            self.result = dict(PLAN, points=[dict(POINT, source=source)])
            self.assertEqual(model.plan(*self.args, brief, [], context)["points"][0]["source"], basis)
        self.result = dict(PLAN, points=[dict(POINT, source=label)])
        with self.assertRaises(agent_generation.InvalidResult):
            model.plan(*self.args, brief, [], dict(context, evidence_groups=[]))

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
