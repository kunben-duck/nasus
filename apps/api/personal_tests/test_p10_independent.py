"""P10. Full-brief decisions, immutable evidence and a P9 planning checkpoint."""
import copy
import unittest
from unittest.mock import patch

from apps.api.app.personal import (cycle_store, cycle_ui, delegate_contract, delegate_html, delegate_repair,
                                    delegate_store, skill_registry)
from apps.api.app.personal.storage import Conflict
from apps.api.personal_tests import test_delegate_flow as fixture

READ = fixture.SOURCE
SECOND = "GET /region 返回 HTTP 200，enabled = true。"
UI = "在“城市”输入框输入“上海”，点击“查询”按钮，页面显示“可配送”。"
MIXED = "\n".join([READ, SECOND, UI])
SCOPE = "范围说明：三条验收条件相互独立，现有环境已准备全部测试数据，接口只读取当前结果，页面从授权入口开始，三项无需联动，不扩展其他场景。"
ANSWERS = [
    "三个场景分别从授权环境独立验证，互不依赖。测试数据由环境提供，直接读取现状并与原文预期比较，不需要设置或修改数据。"
    "页面只核对原文操作后的可见结果，不要求查明接口联动关系，也不测试其他前置状态或异常分支。",
    "只有三项验收条件，均以原始三行需求为准。上一条补充全部是范围说明，不作为独立验收条件。没有第四项，不添加其他测试点。",
]


def cycle(text, **fields):
    return dict(authorized=True, browser_authorized=True, delegation=dict(
        p6=True, requirement=text, answers=[], **fields))


class ContractTests(unittest.TestCase):
    def test_independent_order_and_explicit_assertions(self):
        for brief in [MIXED, SCOPE + "\n" + MIXED, UI + "\n" + READ]:
            with self.subTest(brief=brief):
                rows = delegate_contract.independent(cycle(brief))
                self.assertEqual([r["source"] for r in rows], [s for s in brief.splitlines() if s != SCOPE])
                row = next(row for row in rows if row["source"] == READ)
                self.assertEqual(row["content"]["steps"], [dict(action="GET /delivery",
                                                                expected="返回 HTTP 200，available = true")])

    def test_no_shortcut_for_read_ambiguity_conflicts_missing_data_or_mutations(self):
        for extra in ({"login_required": True}, {"allow_writes": True}, {"browser_authorized": False},
                      {"authorized": False}):
            self.assertFalse(delegate_contract.independent(cycle(MIXED) | extra))
        self.assertFalse(delegate_contract.independent(cycle(MIXED, include_code=True)))
        for brief in ("示例：\n" + MIXED, "禁止以下操作：\n" + MIXED, MIXED + "\n另需确认下单结果。",
                      MIXED.replace("GET /region", "禁止 GET /region"), MIXED.replace("GET /region", "POST /region"),
                      MIXED.replace("GET /region", "GET /login"), MIXED.replace("GET /region", "GET /delivery"),
                      MIXED.replace("enabled = true", "enabled = "), MIXED.replace("查询", "提交"),
                      MIXED + "\n" + UI.replace("可配送", "不可配送"), MIXED + "\n范围说明：不要访问 /delivery。",
                      MIXED.replace("HTTP 200，available = true", "状态码由系统确定"),
                      READ + "\n如果接口可用，" + UI, READ + "\n" + SECOND):
            with self.subTest(brief=brief):
                self.assertFalse(delegate_contract.independent(cycle(brief)))
        for answer in ("接口预期改为 HTTP 404。", "仅验证一个场景。", "页面要额外显示“完成”。", "禁止访问配送接口"):
            current = cycle(MIXED)
            current["delegation"]["answers"] = ANSWERS + [answer]
            self.assertFalse(delegate_contract.independent(current))

    def test_split_only_identical_duplicated_request_never_rewrites_history_or_changes_values(self):
        step = dict(action="GET /delivery", expected=READ)
        original = dict(content=dict(title="配送查询", precondition="", steps=[step]), source=READ)
        row = copy.deepcopy(original)
        self.assertEqual(delegate_repair.split_read_assertions([row], MIXED), 1)
        self.assertEqual(row["content"]["steps"][0], dict(action="GET /delivery",
                                                        expected="返回 HTTP 200，available = true"))
        self.assertEqual(delegate_repair.split_read_assertions([row], MIXED), 0)
        for extra in (dict(case_id="pinned"), dict(based_on={"id": "old"}), dict(source=SECOND)):
            row = copy.deepcopy(original | extra)
            self.assertFalse(delegate_repair.split_read_assertions([row], MIXED))
            self.assertEqual(row, original | extra)
        for edit in ({"action": "GET /region"}, {"expected": READ.replace("true", "false")},
                     {"expected": "返回 HTTP 200"}, {"expected": "GET /delivery 返回 HTTP 200"}):
            row = copy.deepcopy(original)
            row["content"]["steps"][0].update(edit)
            prev = copy.deepcopy(row)
            self.assertFalse(delegate_repair.split_read_assertions([row], MIXED))
            self.assertEqual(row, prev)
        self.assertFalse(delegate_repair.split_read_assertions([original], "禁止" + READ))

    def test_restricted_html_target_explains_the_path_without_sending_a_request(self):
        current = cycle("GET /login 返回 HTTP 200 且返回 HTML。") | dict(entry_path="/login", origin="http://localhost")
        self.assertIsNone(delegate_html.probe(current))
        self.assertIn("敏感操作", delegate_html.incompatible(current))


class FlowTests(unittest.TestCase):
    def setUp(self):
        self.f = f = fixture.DelegationTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.browser = self.enterContext(patch("apps.api.app.personal.cycle_ui_runner.execute",
                                               side_effect=self.browser_result))

    def browser_result(self, origin, case, progress, **kwargs):
        self.assertFalse(kwargs["allow_writes"])
        self.assertEqual([op["action"] for op in case["steps"]], ["open", "fill", "click", "expect_text"])
        steps = []
        for i, op in enumerate(case["steps"], 1):
            item = dict(index=i, method="UI", action=op["action"], source_step=op["source_step"],
                        path=cycle_ui.logical_path(op), status="passed", actual="符合", expected="检查", duration_ms=1)
            steps.append(item)
            progress(item)
        return dict(status="passed", case_id=case["case_id"], steps=steps, duration_ms=4, summary="符合")

    def start(self, source=MIXED):
        f = self.f
        with f.ws.transaction(write=True) as db:
            db.execute("UPDATE designs SET requirement=? WHERE id='req'", (source,))
        f.start()

    def test_complete_mixed_brief_goes_straight_to_independent_review_and_report(self):
        self.start()
        d = self.f.run_once("awaiting_signoff")
        self.assertEqual(self.f.calls, ["review"])
        self.assertEqual(d["delegation"]["criteria"], [READ, SECOND, UI])
        self.assertEqual(d["delegation"]["answers"], [])
        self.assertEqual(self.f.visit.call_count, 2)
        self.browser.assert_called_once()
        self.assertEqual(d["runs"][0]["report"]["passed"], 3)
        self.assertEqual(len(d["runs"][0]["report"]["coverage"]), 3)
        self.f.start()
        again = self.f.run_once("awaiting_signoff")
        self.assertEqual(again["delegation"]["reused"], 3)
        self.assertEqual(self.f.visit.call_count, 4)
        self.assertEqual(self.browser.call_count, 2)

    def test_p9_phantom_fourth_criterion_resumes_same_authorization_once(self):
        f = self.f
        self.start()
        with f.ws.transaction(write=True) as db:
            old = cycle_store.get(db, f.pid, f.id)
            run = old["runs"][-1]
            old["delegation"].update(stage="planning", criteria=[READ, SECOND, UI, "页面只核对原文操作后的可见结果。"],
                                     answers=ANSWERS)
            delegate_store.block(db, old, "缺少操作", questions=["第 4 条验收条件缺少对应操作。"])
        self.assertTrue(f.read()["delegation"]["can_continue"])
        f.action("continue_design")
        with self.assertRaises(Conflict):
            f.action("continue_design")
        result = f.run_once("awaiting_signoff")
        self.assertEqual(result["runs"][0]["id"], run["id"])
        self.assertEqual(result["delegation"]["criteria"], [READ, SECOND, UI])
        self.assertEqual(result["delegation"]["answers"], ANSWERS)
        self.assertEqual(f.calls, ["review"])

    def test_independent_assessment_preserves_review_and_authorization_gates(self):
        def ask(phase, user, data):
            if phase == "review":
                data["issues"] = ["业务规则存在未解决的冲突，需确认地区范围。"]
        self.f.hook = ask
        self.start(SCOPE + "\n" + MIXED)
        result = self.f.run_once("blocked")
        self.assertEqual(self.f.calls, ["review"])
        self.assertFalse(result["delegation"].get("can_continue"))
        self.f.visit.assert_not_called()
        self.browser.assert_not_called()
        self.assertEqual(result["cases"], [])

    def test_disabled_execution_skill_rejects_the_entire_mixed_batch_before_io(self):
        f = self.f
        with f.ws.transaction(write=True) as db:
            skill_registry.configure(db, f.pid, "ui-automation", version="1.0.0", enabled=False)
        self.start()
        d = f.run_once("blocked")
        self.assertIn("浏览器自动化", d["delegation"]["issue"])
        self.assertFalse(d["cases"])
        f.visit.assert_not_called()
        self.browser.assert_not_called()

    def duplicate(self, phase, user, data):
        if phase == "generation":
            data["items"][0]["cases"][0]["steps"][0]["expected"] = READ

    def test_one_shot_local_repair_for_generated_get_without_extra_model_call(self):
        f = self.f
        f.hook = self.duplicate
        f.start()
        result = f.run_once("awaiting_signoff")
        self.assertEqual(f.calls, ["analysis", "planning", "generation", "review"])
        self.assertIn("拆分 1 条 GET", result["runs"][0]["report"]["markdown"])
        self.assertEqual(result["cases"][0]["steps"][0]["expected"], True)
        f.visit.assert_called_once()

    def test_disabled_repair_never_rewrites_generated_assertions(self):
        f = self.f
        with f.ws.transaction(write=True) as db:
            skill_registry.configure(db, f.pid, "case-repair", version="1.0.0", enabled=False)
        f.hook = self.duplicate
        f.start()
        result = f.run_once("blocked")
        self.assertIn("用例修正", result["delegation"]["issue"])
        f.visit.assert_not_called()
