"""Compound UI acceptance through the real dispatcher, including legacy checkpoint retry."""
import json
import unittest
from unittest.mock import patch

from apps.api.app.personal import (cycle_store, cycle_ui, delegate_coverage as coverage, delegate_scope,
                                   delegate_store, provider)
from apps.api.personal_tests import test_delegate_flow as fixture


CLICK = "点击“创建账号”链接"
FILL = "在“姓名”输入框输入“测试样例”"
VALUE = "“姓名”输入框的值为“测试样例”"
SOURCE = f"{CLICK}，{FILL}，{VALUE}。"
NOTE = ("本次只有一项验收条件，以原需求的完整句子为准。点击链接和填写姓名是到达该结果的连续操作，"
        "不单独验收。唯一预期是原文指定的姓名输入框值，仅核对本地回显，不提交表单。")


def row(source, action, expected):
    return dict(source=source, content=dict(steps=[dict(action=action, expected=expected)]))


class CompoundCoverageTests(unittest.TestCase):
    def test_independent_links_can_share_a_start_but_conflicts_still_require_assessment(self):
        link = CLICK + "，页面显示“创建 Nasus 账号”。"
        cycle = dict(authorized=True, browser_authorized=True, delegation=dict(
            p6=True, requirement=link + "\n" + SOURCE, answers=[]))
        self.assertEqual(coverage.explicit_navigation(cycle), [link, SOURCE])
        for key in ("allow_writes", "login_required"):
            self.assertFalse(coverage.explicit_navigation(cycle | {key: True}))
        for other in (link.replace("创建 Nasus 账号", "拒绝访问"), "请先登录。", "示例：" + SOURCE,
                      SOURCE.replace("值为“测试样例”", "值为“不同”"), SOURCE + "刷新页面。"):
            cycle["delegation"]["requirement"] = link + "\n" + other
            self.assertFalse(coverage.explicit_navigation(cycle), other)

    def test_actions_and_explanations_do_not_become_separate_acceptance_tests(self):
        brief = SOURCE + "\n" + NOTE
        for rules in ([CLICK, FILL, VALUE], [SOURCE, NOTE], [SOURCE, NOTE.split("。")[1]],
                      [CLICK + "，" + FILL, VALUE], [SOURCE]):
            self.assertEqual(coverage.checklist(brief, rules, answers=[NOTE]), [SOURCE])
        self.assertEqual(coverage.checklist(SOURCE + "\n" + FILL, [FILL, SOURCE]), [FILL, SOURCE])
        additional = "另外页面显示“完成”。"
        note = NOTE + additional
        self.assertEqual(coverage.checklist(SOURCE + "\n" + note, [SOURCE], answers=[note]), [SOURCE, additional])
        self.assertFalse(list(coverage.scope_notes([note, NOTE + "点击提交。", NOTE + "不同意。"])))

    def test_different_fields_and_punctuation_in_data(self):
        source = "在“城市”输入框输入“上海，浦东”，点击“查询”按钮后，页面显示“已覆盖”。"
        self.assertEqual(coverage.checklist(source, ["点击“查询”按钮后", "页面显示“已覆盖”"]), [source])
        step = coverage.ui_step(source)
        self.assertEqual(step["action"], "在“城市”输入框输入“上海，浦东”，点击“查询”按钮")
        self.assertEqual(step["expected"], "页面显示“已覆盖”")
        self.assertIsNone(coverage.ui_step("禁止" + source))
        self.assertIsNone(coverage.ui_step("示例：" + source))
        self.assertIsNone(coverage.ui_step(source + "点击“保存”。"))
        self.assertIsNone(coverage.ui_step("点击“新增”，在“密码”输入框输入“样例”，页面显示“完成”。"))

    def test_order_inputs_and_all_results_must_match(self):
        for action in (CLICK, FILL, FILL + "，" + CLICK, CLICK + "，" + FILL.replace("样例", "示例")):
            with self.subTest(action=action):
                self.assertEqual(coverage.links([SOURCE], [row(SOURCE, action, VALUE)]), [[]])
        simple = CLICK + "，页面显示“创建账号”且URL为 /register。"
        self.assertEqual(coverage.links([simple], [row(simple, CLICK, "页面显示“创建账号”")]), [[]])
        other = SOURCE.replace("测试样例", "样例二")
        self.assertEqual(coverage.checklist(SOURCE + other, [CLICK, FILL, VALUE]), [SOURCE, other])
        quote = SOURCE.replace("测试样例", "点击“保存”")
        self.assertFalse(coverage.fragment_of("点击“保存”", quote))

    def test_local_echo_never_infers_later_persistence_or_changes_scope(self):
        cycle = dict(authorized=True, browser_authorized=True, delegation=dict(
            p6=True, requirement=SOURCE, answers=[]))
        self.assertEqual(coverage.explicit_echo(cycle), SOURCE)
        for options in (dict(allow_writes=True), dict(login_required=True), dict(browser_authorized=False)):
            self.assertIsNone(coverage.explicit_echo(cycle | options))
        for source in (SOURCE + "刷新后检查。", SOURCE.replace(CLICK, "点击“保存”按钮"),
                       SOURCE.replace(VALUE, "页面显示“测试样例”"), SOURCE.replace(VALUE, "“姓名”输入框的值为“其他”"),
                       SOURCE + "请先选择类型。", SOURCE.replace(VALUE, "“昵称”输入框的值为“测试样例”")):
            cycle["delegation"].update(requirement=source)
            self.assertIsNone(coverage.explicit_echo(cycle), source)
        cycle["delegation"].update(requirement=SOURCE, answers=["还需要刷新后核对。"])
        self.assertIsNone(coverage.explicit_echo(cycle))


class CompoundDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.flow = f = fixture.DelegationTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        with f.ws.transaction(write=True) as db:
            db.execute("UPDATE designs SET requirement=? WHERE id='req'", (SOURCE,))
        self.fragments = [CLICK, FILL, VALUE]
        f.hook = self.reply
        self.enterContext(patch("apps.api.app.personal.cycle_ui_runner.execute", self.browser_result))

    def reply(self, phase, user, data):
        if phase == "analysis":
            data.update(criteria=self.fragments)
        elif phase == "planning":
            self.assertEqual(user["context"]["quality"]["criteria"], [SOURCE])
            data.update(points=[dict(title=f"步骤 {n}", source=s) for n, s in enumerate(self.fragments)])
        elif phase == "review":
            case, = user["cases"]
            self.assertEqual(case["source"], SOURCE)
            self.assertEqual(case["content"]["steps"], [dict(action=CLICK + "，" + FILL, expected=VALUE)])
        else:
            self.fail("Explicit action group should be drafted from the original instruction")

    def browser_result(self, origin, case, progress, *, allow_writes, frame, stopping, browser_path):
        self.assertEqual(browser_path, "")
        self.assertFalse(allow_writes)
        expected = ["open", "click", "fill", "expect_value"] if case["basis"] == SOURCE else ["open", "click", "expect_text"]
        self.assertEqual([s["action"] for s in case["steps"]], expected)
        steps = []
        for i, step in enumerate(case["steps"], 1):
            item = dict(index=i, status="passed", method="UI", path=cycle_ui.logical_path(step),
                        source_step=step["source_step"], expected="检查", actual="检查通过",
                        action=step["action"], duration_ms=1)
            steps.append(item)
            progress(item)
        return dict(case_id=case["case_id"], steps=steps, status="passed", summary="通过", duration_ms=4)

    def verify(self):
        detail = self.flow.run_once("awaiting_signoff")
        self.assertEqual(detail["delegation"]["criteria"], [SOURCE])
        self.assertFalse(detail["delegation"]["questions"])
        report = detail["runs"][0]["report"]
        self.assertTrue(report["eligible"], report["blockers"])
        self.assertEqual(report["coverage"][0]["checks"][0]["assertions"], [4])
        self.assertIn("检查控件值", report["markdown"])
        return detail

    def interpret(self, responses):
        f = self.flow
        step = dict(action="轻触『查询』以核对配送范围", expected="页面显示『可配送』")
        rule = step["action"] + "，" + step["expected"] + "。"
        with f.ws.transaction(write=True) as db:
            db.execute("UPDATE designs SET requirement=? WHERE id='req'", (rule,))
        requests = []

        def generate(phase, user, data):
            if phase == "analysis":
                data.update(criteria=[rule])
            elif phase == "planning":
                data.update(points=[dict(title="查询", source=rule)])
            elif phase == "generation":
                data["items"][0]["cases"][0]["steps"] = [step]

        def reply(url, key, body, on_delta=None):
            inputs = json.loads(body["messages"][1]["content"])
            if "steps" not in inputs:
                return f.reply(url, key, body, on_delta)
            requests.append(inputs)
            self.assertEqual(inputs["steps"], [step])
            self.assertNotIn("tools", body)
            self.assertFalse(f.read()["cases"])
            result = responses[len(requests) - 1]
            if isinstance(result, provider.ModelError):
                raise result
            return dict(choices=[dict(message=dict(role="assistant", content=json.dumps(result)),
                                      finish_reason="stop")])

        f.hook = generate
        self.enterContext(patch.object(provider, "post_chat", side_effect=reply))
        f.start(model_planning=True)
        return requests

    def test_empty_ui_plan_retries_only_interpretation_with_feedback(self):
        valid = [dict(source_step=1, action="click", selector="查询"),
                 dict(source_step=1, action="expect_text", value="可配送")]
        requests = self.interpret([dict(steps=[]), dict(steps=valid)])
        detail = self.flow.run_once("awaiting_signoff")
        self.assertEqual(self.flow.calls, ["analysis", "planning", "generation", "review"])
        self.assertEqual(len(requests), 2)
        self.assertNotIn("feedback", requests[0])
        self.assertIn("steps", requests[1]["feedback"])
        self.assertEqual(detail["runs"][0]["report"]["passed"], 1)
        self.assertEqual(detail["cases"][0]["plan_source"], "model")
        self.assertIn("自动纠错", str(detail["delegation"]["repairs"]))

    def test_persistent_ui_format_error_stops_before_admitting_any_case(self):
        requests = self.interpret([{}, dict(steps=[])])
        detail = self.flow.run_once("blocked")
        self.assertEqual(len(requests), 2)
        self.assertFalse(detail["delegation"]["questions"])
        self.assertFalse(detail["delegation"]["response_unknown"])
        self.assertFalse(detail["cases"])
        self.assertFalse(detail["runs"][0]["results"])

    def test_truncated_ui_plan_retries_only_interpretation_before_execution(self):
        valid = [dict(source_step=1, action="click", selector="查询"),
                 dict(source_step=1, action="expect_text", value="可配送")]
        requests = self.interpret([provider.OutputTruncated(4096, 4096), dict(steps=valid)])
        detail = self.flow.run_once("awaiting_signoff")
        self.assertEqual(len(requests), 2)
        self.assertIn("紧凑", requests[-1]["feedback"])
        self.assertEqual(detail["runs"][0]["report"]["passed"], 1)
        self.assertEqual(self.flow.calls, ["analysis", "planning", "generation", "review"])

    def test_uncertain_ui_response_keeps_billing_warning_and_never_retries(self):
        requests = self.interpret([provider.ModelError("temporary-key", unknown=True)])
        detail = self.flow.run_once("blocked")
        self.assertEqual(len(requests), 1)
        self.assertTrue(detail["delegation"]["response_unknown"])
        self.assertIn("可能已计费", detail["delegation"]["issue"])
        self.assertNotIn("temporary-key", str(detail))
        self.assertFalse(detail["cases"])

    def test_unexpected_ui_step_fields_are_not_retried_as_format_errors(self):
        requests = self.interpret([dict(steps=[dict(source_step=1, action="click", selector="查询", script="x")])])
        detail = self.flow.run_once("blocked")
        self.assertEqual(len(requests), 1)
        self.assertIn("未经允许", detail["delegation"]["issue"])
        self.assertFalse(detail["cases"])

    def test_standalone_click_with_same_link_as_historical_chain_is_a_separate_case(self):
        f = self.flow
        f.start()
        prior = self.verify()["cases"][0]["case_id"]
        rules = ["点击“创建账号”链接，页面显示“创建 Nasus 账号”。", "点击“系统画像”链接，页面显示“系统画像”。"]
        with f.ws.transaction(write=True) as db:
            db.execute("INSERT INTO designs(id,project_id,status,requirement) VALUES('navigation',?,'draft',?)",
                       (f.pid, "\n".join(rules)))

        def respond(phase, user, data):
            self.assertEqual(phase, "review")
            self.assertEqual([r["source"] for r in user["cases"]], rules)

        f.hook = respond
        f.start(design_id="navigation")
        detail = f.run_once("awaiting_signoff")
        self.assertEqual(detail["delegation"]["history_count"], 1)
        self.assertEqual(detail["delegation"]["reused"], 0)
        self.assertNotIn(prior, detail["runs"][0]["case_ids"])
        self.assertEqual(f.calls, ["review", "review"])
        self.assertEqual(detail["runs"][0]["report"]["passed"], 2)

    def test_fresh_run_separates_two_independent_paths_from_the_same_link(self):
        f = self.flow
        rules = [CLICK + "，页面显示“创建 Nasus 账号”。", SOURCE]
        with f.ws.transaction(write=True) as db:
            db.execute("UPDATE designs SET requirement=? WHERE id='req'", ("\n".join(rules),))

        def respond(phase, user, data):
            self.assertEqual(phase, "review")
            self.assertEqual([r["source"] for r in user["cases"]], rules)

        f.hook = respond
        f.start()
        detail = f.run_once("awaiting_signoff")
        run, = detail["runs"]
        self.assertEqual(f.calls, ["review"])
        self.assertEqual([len(r["steps"]) for r in run["results"]], [3, 4])
        self.assertEqual(detail["delegation"]["answers"], [])
        self.assertIn("主控计划", run["report"]["markdown"])
        self.assertIn("拆分为 2 个测试点", run["report"]["markdown"])

    def test_split_analysis_completes_in_one_case_then_reuses_the_whole_group(self):
        f = self.flow
        f.start()
        first = self.verify()
        self.assertEqual(f.calls, ["review"])
        self.assertFalse(first["delegation"]["answers"])
        self.fragments = [SOURCE]
        f.start()
        second = self.verify()
        self.assertEqual(second["delegation"]["reused"], 1)
        self.assertEqual(second["cases"][0]["case_id"], first["cases"][0]["case_id"])

    def test_previously_blocked_echo_can_resume_without_an_answer(self):
        f = self.flow
        f.start()
        with f.ws.transaction(write=True) as db:
            c = cycle_store.get(db, f.pid, f.id)
            delegate_store.block(db, c, "旧评估", questions=["控件已存在吗？", "需要刷新吗？"])
        self.assertTrue(f.read()["delegation"]["can_continue"])
        f.action("continue_design")
        detail = self.verify()
        self.assertEqual(detail["delegation"]["answers"], [])
        self.assertEqual(detail["runs"][0]["id"], c["runs"][0]["id"])
        self.assertEqual(f.calls, ["review"])

    def test_context_outside_closed_ui_grammar_still_uses_planner_then_merges_fragments(self):
        f = self.flow
        with f.ws.transaction(write=True) as db:
            db.execute("UPDATE designs SET requirement=? WHERE id='req'", ("背景：内部测试环境。\n" + SOURCE,))
        f.start()
        self.verify()
        self.assertEqual(f.calls, ["analysis", "planning", "review"])

    def test_prior_click_only_case_does_not_replace_the_chain_or_get_revised(self):
        f = self.flow
        old = row(CLICK + "，页面显示“注册”。", CLICK, "页面显示“注册”")
        old["point"] = "注册入口"
        old["content"].update(title=old["point"], precondition="")
        with f.ws.transaction(write=True) as db:
            db.execute("INSERT INTO designs(id,project_id,status,requirement) VALUES('old',?,'draft',?)",
                       (f.pid, old["source"]))
            ref, = delegate_scope.publish(db, f.pid, "old", 1, old["source"], [old], "prior")
        f.start()
        detail = self.verify()
        self.assertGreater(detail["delegation"]["history_count"], 0)
        self.assertNotEqual(detail["cases"][0]["case_id"], ref.case_id)
        self.assertNotIn("based_on", detail["cases"][0])

    def test_retry_replans_old_generation_without_losing_constraints_or_run(self):
        f = self.flow
        f.start()
        with f.ws.transaction(write=True) as db:
            c = cycle_store.get(db, f.pid, f.id)
            d = c["delegation"]
            d.update(stage="generation", answers=[NOTE], criteria=[SOURCE, NOTE], issue="缺少原文依据")
            old = c["runs"][0]["id"]
            c.update(status="blocked", _active=False, _work=dict(
                quality=dict(criteria=d["criteria"]), context=dict(history=[], _roots=[]), requires=[],
                points=[dict(title="旧测试点", source=NOTE)], rows=[], cursor=0, retried=["generation:0"]))
            cycle_store.save(db, c)
        self.fragments = [SOURCE, NOTE]
        f.action("retry")
        detail = self.verify()
        self.assertEqual(f.calls, ["review"])
        self.assertEqual(detail["runs"][0]["id"], old)
        self.assertEqual(detail["delegation"]["answers"], [NOTE])

    def test_no_bypass_of_review_or_forbidden_action(self):
        f = self.flow
        def stop(phase, user, data):
            self.reply(phase, user, data)
            if phase == "review":
                data.update(issues=["输入值有冲突"])
        f.hook = stop
        f.start()
        blocked = f.run_once("blocked")
        self.assertFalse(blocked["cases"])
        self.assertFalse(blocked["delegation"].get("can_continue"))
        f.hook = self.reply
        with f.ws.transaction(write=True) as db:
            db.execute("UPDATE designs SET requirement=? WHERE id='req'", (SOURCE + "不得" + CLICK + "。",))
        f.start()
        self.assertFalse(f.run_once("blocked")["cases"])
