"""Verified excerpts are the only source of authority for executable cases."""
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from apps.api.app.personal import agent_generation, delegate_checks as checks, provider


def criterion(text, *excerpts, number=1):
    evidence = []
    for fragment in excerpts:
        start = text.index(fragment)
        evidence.append(dict(start=start, end=start + len(fragment), text=fragment))
    return dict(id=f"AC-{number:03d}", description="归纳描述不参与执行", verification="semantic",
                verdict="supported", evidence=evidence)


def cycle(text, *items):
    return dict(allow_writes=False, explore=True, entry_path="/",
                delegation=dict(requirement=text, answers=[], acceptance=list(items),
                                criteria=[item["description"] for item in items]))


def content(action, expected):
    return dict(title="场景", precondition="", steps=[dict(action=action, expected=expected)])


def plan(text, items, points=(), history=(), reuse=(), revisions=()):
    result = dict(questions=[], points=points, reuse=reuse, revisions=revisions)
    reply = SimpleNamespace(tool_calls=[], content=json.dumps(result))
    with patch.object(agent_generation.agent_model, "_complete", return_value=reply):
        return agent_generation.plan(None, "", None, requirement=text, question="", answer="", history=history,
                                     context={"quality": {"acceptance": items}}, acceptance=items)


class EvidenceBinding(unittest.TestCase):
    def test_split_goal_reaches_browser_plan_with_exact_original_source(self):
        action, expected = "查询订单 A1001 的状态", "页面显示“已发货”"
        text = action + "，\n" + expected + "。"
        item = criterion(text, action, expected)
        c = cycle(text, item)
        planned = plan(text, [item], [dict(title="订单状态", source="AC-001")])
        row = dict(planned["points"][0], content=content(action, expected))
        self.assertEqual(row["source"], text.rstrip("。"))
        checks.validate_batch(c, [row])
        self.assertEqual(row["criterion_ids"], ["AC-001"])
        checks.check_source(c, row)
        operations = checks.compile_case(None, c, row, lambda _: None)["steps"]
        self.assertEqual([s["action"] for s in operations], ["open", "fill", "click", "expect_text"])
        self.assertEqual(operations[1]["value"], "A1001")
        self.assertEqual(operations[-1]["value"], "已发货")

    def test_when_then_query_uses_exact_unmodified_basis_and_keeps_negation(self):
        action, expected = "查询订单 A1001 的状态", "页面不显示“已发货”"
        for first, second in [("【When】", "【Then】"), ("When: ", "Then: ")]:
            text = first + action + "\n" + second + expected
            item = criterion(text, action, expected)
            c = cycle(text, item)
            result = plan(text, [item], [dict(title="订单状态", source="AC-001")])
            row = dict(result["points"][0], content=content(action, expected))
            checks.validate_batch(c, [row])
            checks.check_source(c, row)
            operations = checks.compile_case(None, c, row, lambda _: None)["steps"]
            self.assertEqual(operations[-1]["action"], "expect_hidden")
            self.assertEqual(row["source"], text[len(first):])
            changed = dict(row, content=content(action, expected.replace("不", "")))
            with self.assertRaises(checks.NeedsInput):
                checks.compile_case(None, c, changed, None)

    def test_independent_passages_are_covered_separately_and_cannot_span_other_actions(self):
        a = "查询订单 A1001 的状态，页面显示“已发货”。"
        b = "查询订单 B1002 的状态，页面显示“待发货”。"
        text = a + "\n点击删除，页面显示“已删除”。\n" + b
        item = criterion(text, a, b)
        c = cycle(text, item)
        rows = [{"source": a}, {"source": b}]
        checks.check_plan_coverage(c, rows)
        self.assertEqual([r["criterion_ids"] for r in rows], [["AC-001"], ["AC-001"]])
        with self.assertRaisesRegex(checks.NeedsInput, "AC-001 第 2 段"):
            checks.check_plan_coverage(c, rows[:1])
        with self.assertRaises(checks.NeedsInput):
            checks.check_plan_coverage(c, [{"source": text}])
        with self.assertRaises(provider.DraftError):
            plan(text, [item], [dict(title="订单", source="AC-001")])

    def test_one_case_can_link_multiple_conditions_and_answers_using_absolute_positions(self):
        text = "GET /items 返回 HTTP 200，\ncount = 10。"
        first, second = text.splitlines()
        c = cycle(text, criterion(text, first), criterion(text, second, number=2))
        c["delegation"].update(requirement=first, answers=[second])
        row = dict(source=text, content=content("GET /items", "HTTP 200，\ncount = 10"))
        checks.check_plan_coverage(c, [row])
        self.assertEqual(row["criterion_ids"], ["AC-001", "AC-002"])
        checks.check_source(c, row)
        self.assertEqual(checks.compile_case(None, c, row, None)["steps"][0]["expected"], 10)
        with self.assertRaises(checks.NeedsInput):
            checks.check_plan_coverage(c, [{"source": text[:-2]}])

    def test_verified_id_cannot_bypass_write_scope_expected_values_or_new_permissions(self):
        text = "点击“提交”，页面显示“待审批”。"
        item = criterion(text, "点击“提交”", "页面显示“待审批”。")
        c = cycle(text, item)
        source = plan(text, [item], [dict(title="提交", source=item["id"])])["points"][0]["source"]
        row = dict(source=source, content=content("点击“提交”", "页面显示“待审批”"))
        checks.validate_batch(c, [row])
        with self.assertRaisesRegex(checks.NeedsInput, "写入"):
            checks.compile_case(None, c, row, None)
        changed = dict(row, content=content("点击“提交”", "页面显示“已通过”"))
        with self.assertRaises(checks.NeedsInput):
            checks.check_source(c, changed)

    def test_unverified_unknown_id_omissions_wrong_offsets_and_duplicates_fail_closed(self):
        text = "页面不可配送。"
        item = criterion(text, text)
        for source in ["AC-701", item["description"]]:
            with self.subTest(source=source), self.assertRaises(provider.DraftError):
                plan(text, [item], [dict(title="错误引用", source=source)])
        for invalid in (dict(item, verification="pending"), dict(item, evidence=[dict(item["evidence"][0], end=1)])):
            with self.assertRaises(checks.NeedsInput):
                checks.check_plan_coverage(cycle(text, invalid), [dict(source=text)])
        for requirement, source in [(text, "可配送"), (text * 2, text)]:
            with self.assertRaises(checks.NeedsInput):
                checks.check_plan_coverage(cycle(requirement, item), [dict(source=source)])
        with self.assertRaises(provider.DraftError):
            plan(text, [], [dict(title="旧路径不能引用编号", source=item["id"])])

    def test_historical_reuse_and_revision_must_retain_approved_sources(self):
        text = "点击查询，页面显示“未发货”。"
        item = criterion(text, text)
        case = content("点击查询", "页面显示“未发货”")
        prior = dict(case_id="a", revision=2, design_revision=1, confirmed=True, content=case)
        ref = dict(case_id="a", reason="复用", source="AC-001")
        old = dict(prior, content=content("点击查询", "页面显示“已发货”"))
        for existing, proposals in ((prior, dict(reuse=[ref])), (old, dict(revisions=[dict(ref, content=case)]))):
            result = plan(text, [item], history=[existing], **proposals)
            rows = checks.historical(result, {"history": [existing]})
            checks.validate_batch(cycle(text, item), rows)
            self.assertEqual(rows[0]["source"], text)
            self.assertEqual(rows[0]["criterion_ids"], ["AC-001"])

    def test_recovery_cannot_turn_a_conflict_or_rewrite_into_execution_authority(self):
        text = "同一订单不允许重复提交。"
        item = criterion(text, text)
        point = dict(title="订单重复提交限制", source="AC-001")
        item.update(description="同一订单只能提交一次。")
        self.assertEqual(plan(text, [item], [point])["points"][0]["source"], text)
        del item["verdict"]
        with self.assertRaises(checks.NeedsInput):
            checks.check_plan_coverage(cycle(text, item), [dict(source=text)])
        item.update(verification="exact", description=text, fallback=True,
                    original_description="同一订单允许重复提交。", correction_reason="原文禁止重复提交。")
        self.assertEqual(plan(text, [item], [point])["points"][0]["source"], text)
        with_prefix = "仅对已付款订单，" + text
        clipped = dict(item, evidence=criterion(with_prefix, text)["evidence"])
        with self.assertRaises(checks.NeedsInput):
            checks.check_plan_coverage(cycle(with_prefix, clipped), [dict(source=text)])
        for change in (
            dict(verdict="clarify"), dict(verdict="unsupported"), dict(issue_kind="conflict"),
            dict(verification="semantic"), dict(description=item["original_description"]),
            dict(verification="normalized", fallback=False, description=item["original_description"]),
            dict(verification="semantic", fallback=False, verdict=None),
        ):
            with self.subTest(change=change):
                invalid = dict(item, **change)
                with self.assertRaises(provider.DraftError):
                    plan(text, [invalid], [point])
                with self.assertRaises(checks.NeedsInput):
                    checks.check_plan_coverage(cycle(text, invalid), [dict(source=text)])

    def test_previous_runs_keep_original_coverage_semantics(self):
        c = dict(delegation=dict(criteria=["页面不可配送。"]))
        rows = [dict(source="页面不可配送")]
        checks.check_plan_coverage(c, rows)
        self.assertNotIn("criterion_ids", rows[0])
        with self.assertRaises(checks.NeedsInput):
            checks.check_plan_coverage(c, [dict(source="页面可配送")])
