"""P7 multi-stage planning, traceability and authorization, without a browser or provider."""
from copy import deepcopy
import unittest
from unittest.mock import patch

from apps.api.app.personal import cycle_planning, cycle_workflow, delegate_checks


def case(*pairs):
    return dict(title="工单处理", precondition="", steps=[dict(action=a, expected=e) for a, e in pairs])


def original(content):
    return "；".join(s["action"] + "，" + s["expected"] for s in content["steps"]) + "。"


FORM = case(("点击“新增工单”，在标题输入框输入“设备检修”，点击“提交”", "页面显示“待审批”"),
            ("点击“审批通过”", "页面显示“已通过”"))
ENTRY = "/app?env=qa#/tickets"


def compile_case(content, *, source=None, brief=None, writes=True, explore=True):
    source = source or original(content)
    cycle = dict(explore=explore, entry_path=ENTRY, model_planning=True, allow_writes=writes,
                 delegation=dict(requirement=brief or source, answers=[]))
    row = dict(point="工单流程", source=source, content=content)
    events = []
    delegate_checks.check_source(cycle, row)
    plan = delegate_checks.compile_case(None, cycle, row, events.append)
    return plan, events


class Workflows(unittest.TestCase):
    def test_one_business_case_with_ordered_intermediate_and_final_checks(self):
        plan, log = compile_case(FORM)
        self.assertEqual(plan["plan_source"], "workflow")
        self.assertEqual([(s["source_step"], s["action"], s["selector"], s["value"]) for s in plan["steps"]], [
            (0, "open", "", ""), (1, "click", "新增工单", ""), (1, "fill", "标题", "设备检修"),
            (1, "click", "提交", ""), (1, "expect_text", "", "待审批"),
            (2, "click", "审批通过", ""), (2, "expect_text", "", "已通过")])
        self.assertEqual(plan["steps"][0]["path"], ENTRY)
        self.assertIn("2 个业务阶段", log[0])
        self.assertNotIn("设备检修", str(log))

    def test_named_operations_scoped_edit_combined_results_and_spa_paths(self):
        form = case(("创建工单，填写标题为“设备；检修，甲”，选择地区为“华东”，提交", "页面显示“待审批”"),
                    ("点击“A1001行的编辑”，修改标题为“巡检”，保存", "页面显示“已保存”，且不显示“保存失败”"),
                    ("审批通过", "路径为 #/finished"))
        plan, _ = compile_case(form)
        steps = plan["steps"]
        self.assertEqual([s["action"] for s in steps],
                         ["open", "click", "fill", "select", "click", "expect_text",
                          "click", "fill", "click", "expect_text", "expect_hidden", "click", "expect_url"])
        self.assertEqual([steps[i]["selector"] for i in (1, 2, 3, 6, 7, 11)],
                         ["创建工单", "标题", "地区", "A1001行的编辑", "标题", "审批通过"])
        self.assertEqual(steps[2]["value"], "设备；检修，甲")
        self.assertEqual(steps[-1]["path"], "/app#/finished")

    def test_query_then_read_and_check_is_still_readonly(self):
        form = case(("查询工单 A1001 的状态", "页面显示“待审批”"),
                    ("点击详情", "页面显示“设备检修”，提交按钮不可用"))
        steps = compile_case(form, writes=False)[0]["steps"]
        self.assertEqual([s["action"] for s in steps], [
            "open", "fill", "click", "expect_text", "click", "expect_text", "expect_disabled"])
        self.assertFalse(cycle_workflow.writes(steps))
        view = case(("查看审批列表", "页面显示“待处理”"))
        self.assertEqual(compile_case(view, writes=False)[0]["steps"][1]["selector"], "审批列表")

    def test_generated_content_cannot_reorder_change_or_omit_any_stage(self):
        source = original(FORM)
        for change in (
                lambda rows: rows.reverse(), lambda rows: rows.pop(), lambda rows: rows.pop(0),
                lambda rows: rows[0].update(action="点击提交"),
                lambda rows: rows[0].update(action=rows[0]["action"].replace("设备检修", "设备采购")),
                lambda rows: rows[0].update(action=rows[0]["action"] + "，点击确认"),
                lambda rows: rows[1].update(action="点击审批拒绝"),
                lambda rows: rows[1].update(expected=rows[0]["expected"]),
                lambda rows: rows[1].update(expected="“已通过”")):
            form = deepcopy(FORM)
            change(form["steps"])
            with self.subTest(form=form), self.assertRaises(delegate_checks.NeedsInput):
                compile_case(form, source=source)

    def test_forbidden_actions_or_partial_source_cannot_be_approved(self):
        source = original(FORM)
        for brief in ("禁止" + source, "反例：\n" + source, source + "不得审批。", source[:-1] + "且不显示“错误”。"):
            with self.subTest(brief=brief), self.assertRaises(delegate_checks.NeedsInput):
                compile_case(FORM, brief=brief)
        for row in FORM["steps"]:
            partial = dict(FORM, steps=[row])
            with self.assertRaises(delegate_checks.NeedsInput):
                compile_case(partial, brief=source)

    def test_write_opt_in_required_before_plan_is_admitted_or_model_called(self):
        with patch.object(cycle_planning, "_from_model", side_effect=AssertionError("Unexpected model")):
            for form in (FORM, case(("点击“提交”", "页面显示“待审批”")),
                         case(("点击“保 存”", "页面显示“已保存”"))):
                for explore in (True, False):
                    with self.subTest(form=form, explore=explore), self.assertRaisesRegex(
                            delegate_checks.NeedsInput, "授权写入"):
                        compile_case(form, writes=False, explore=explore)

    def test_confirmed_workflow_reuses_its_frozen_revision(self):
        c = dict(explore=True, entry_path=ENTRY, model_planning=True, allow_writes=True)
        saved = dict(steps=[], content=FORM)
        steps, mode, reason = cycle_planning.prepare(None, c, saved, None)
        self.assertEqual((steps, mode, reason), (compile_case(FORM)[0]["steps"], "workflow", ""))
        self.assertEqual(cycle_planning.prepare(None, dict(c, allow_writes=False), saved, None)[1], "unresolved")

    def test_previously_approved_multi_step_phrasing_can_still_use_the_optional_model(self):
        form = case(("轻触『查询』以核对配送范围", "页面显示『可配送』"),
                    ("点击详情", "页面显示“免运费”"))
        approved = dict(steps=[], content=form)
        cycle = dict(entry_path=ENTRY, model_planning=True, explore=True, allow_writes=False, _model="stub")
        proposals = [dict(source_step=1, action="click", selector="查询"),
                     dict(source_step=1, action="expect_text", value="可配送"),
                     dict(source_step=2, action="click", selector="详情"),
                     dict(source_step=2, action="expect_text", value="免运费")]
        from apps.api.app.personal import cycle_intent
        desired = cycle_intent.validate(form, ENTRY, proposals)
        with patch.object(cycle_planning, "_from_model", return_value=desired):
            self.assertEqual(cycle_planning.prepare(None, cycle, approved, lambda _: None), (desired, "model", ""))

    def test_split_sources_do_not_let_an_incomplete_review_skip_the_write_stage(self):
        first = "查询工单 A1001 的状态，页面显示“待审批”"
        second = "点击审批通过，页面显示“已通过”"
        flow = first + "；" + second
        c = dict(explore=True, delegation=dict(requirement=flow + "。", answers=[], criteria=[first]))
        row = dict(source=first, content=case(("查询工单 A1001 的状态", "页面显示“待审批”")))
        with self.assertRaises(delegate_checks.NeedsInput):
            delegate_checks.validate_batch(c, [row])
        with self.assertRaises(ValueError):
            cycle_workflow.check_scope(flow, [dict(source=first), dict(source=second)])
        with self.assertRaisesRegex(ValueError, "重复纳入"):
            cycle_workflow.check_scope(flow, [dict(source=flow), dict(source=flow + "。")])
        cycle_workflow.check_scope(flow, [dict(source=flow)])

    def test_linked_clause_and_quoted_punctuation_preserve_negative_assertions(self):
        content = case(("创建工单，填写标题为“提交后显示待办”，提交", "应显示“已提交”，且页面不应显示“提交失败”"),
                       ("点击审批", "页面显示“已通过”"))
        source = original(content).replace("提交，应显示", "提交后应显示")
        plan = compile_case(content, source=source)[0]
        self.assertEqual(plan["steps"][2]["value"], "提交后显示待办")
        self.assertEqual(plan["steps"][5]["action"], "expect_hidden")

    def test_frozen_plan_rejects_shape_preserving_changes_without_replanning(self):
        frozen = dict(compile_case(FORM)[0], content=FORM, entry_path=ENTRY)
        with patch.object(cycle_planning, "_from_model", side_effect=AssertionError("Unexpected model")):
            cycle_workflow.verify_frozen(frozen, True)
            changed = deepcopy(frozen)
            changed["basis"] = original(FORM)
            changed["steps"][2]["value"] = "设备采购"
            changed["content"]["steps"][0]["action"] = FORM["steps"][0]["action"].replace("设备检修", "设备采购")
            with self.assertRaises(ValueError):
                cycle_workflow.verify_frozen(changed, True)
            with self.assertRaises(cycle_workflow.MissingPermission):
                cycle_workflow.verify_frozen(frozen, False)
            for index, change in [(0, dict(path="/unrelated")), (1, dict(selector="编辑工单")),
                                  (2, dict(value="设备采购")), (3, dict(selector="发布")),
                                  (4, dict(value="已通过")), (5, dict(selector="驳回")),
                                  (6, dict(action="expect_hidden", value="", selector="已驳回"))]:
                tampered = deepcopy(frozen)
                tampered["steps"][index].update(change)
                with self.subTest(step=index), self.assertRaises(ValueError):
                    cycle_workflow.verify_frozen(tampered, True)

    def test_legacy_frozen_case_keeps_original_plan_but_requires_write_consent(self):
        saved = dict(plan_source="local", steps=[dict(action="click", selector="保存")])
        cycle_workflow.verify_frozen(saved, True)
        with self.assertRaises(cycle_workflow.MissingPermission):
            cycle_workflow.verify_frozen(saved, False)
        saved["steps"][0]["selector"] = "查询"
        cycle_workflow.verify_frozen(saved, False)
