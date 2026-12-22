"""The release decision must survive a fresh check of the frozen acceptance trace."""
from copy import deepcopy
import unittest

from apps.api.app.personal import cycle_quality
from apps.api.personal_tests import test_cycle_quality as fixture


class TraceReportTests(unittest.TestCase):
    def setUp(self):
        f = fixture.CycleQualityTests()
        f.setUp()
        self.cycle = f.cycle
        self.run = f.run_for("b1", fixture.result("A", "passed"), fixture.result("B", "passed"))
        self.cycle["cases"].append(fixture.case("B"))
        source = "保存文章后，重新读取标题。"
        answer = "返回新标题。"
        other = "查询记录时，应显示保存时间。"
        brief = source + "\n" + other + "\n" + answer

        def span(text):
            start = brief.index(text)
            return dict(text=text, start=start, end=start + len(text))

        items = [
            dict(id="AC-001", description="保存后回读新标题", verification="semantic", verdict="supported",
                 reason="补充说明明确了回读结果",
                 evidence=[span(source), span(answer)]),
            dict(id="AC-002", description=other, verification="exact", evidence=[span(other)]),
        ]
        self.cycle["delegation"] = dict(
            design_id="design-A", design_revision=3, stage="execution", questions=[], review="通过",
            requirement=source + "\n" + other, answers=[answer], generated=1, reused=1,
            summary="覆盖两条需求", risks=[], code_summary="", acceptance=items,
            criteria=[item["description"] for item in items],
            repairs=[dict(round=1, stage="generation", target="generation", reason="预期值与原文不符"),
                     dict(round=2, stage="review", target="planning", reason="遗漏 | 内容\n# <标签>")])
        # Each independently authorized source has to be explicitly linked.
        self.cycle["cases"][0].update(basis=source, reused=False, criterion_ids=["AC-001"])
        self.cycle["cases"][1].update(basis=other + "\n" + answer, reused=True,
                                     criterion_ids=["AC-001", "AC-002"])

    def test_multisegment_evidence_answers_case_links_and_repairs_are_frozen(self):
        original = deepcopy(self.cycle)
        report = cycle_quality.make_report(self.cycle, self.run)
        self.assertEqual(self.cycle, original)
        self.assertTrue(report["eligible"], report["blockers"])
        text = report["markdown"]
        self.assertIn("AC-001 | 保存后回读新标题 | 语义复核通过 · 补充说明明确了回读结果 | TC-A、TC-B", text)
        self.assertIn("AC-002 | 查询记录时，应显示保存时间。 | 原文一致 | TC-B", text)
        second = self.cycle["delegation"]["acceptance"][0]["evidence"][1]
        self.assertIn(f'AC-001 | 2 | {second["start"]} | {second["end"]} | 返回新标题。', text)
        self.assertIn("1 | 用例生成 | 用例生成 | 预期值与原文不符", text)
        self.assertIn(r"2 | 质量复核 | 测试设计 | 遗漏 \| 内容 \# &lt;标签&gt;", text)
        self.run["report"] = report
        self.cycle["delegation"]["answers"][0] = "返回旧标题。"
        self.assertFalse(cycle_quality.make_report(self.cycle, self.run)["eligible"])
        self.assertEqual(cycle_quality.render_report(self.cycle, self.run), text)

    def test_unverified_wrong_or_orphaned_trace_cannot_authorize_release(self):
        for change in (
            lambda item, case: item.update(verification="pending"),
            lambda item, case: item.update(verification="exact"),
            lambda item, case: item.update(verdict="contradicted"),
            lambda item, case: item.update(description="替换描述"),
            lambda item, case: item.update(id="AC-002"),
            lambda item, case: item.update(evidence=[]),
            lambda item, case: item["evidence"][0].update(start=1),
            lambda item, case: item["evidence"][0].update(text="未经确认的内容"),
            lambda item, case: case.update(criterion_ids=["AC-002"]),
            lambda item, case: case.update(criterion_ids=["AC-001", "AC-009"]),
            lambda item, case: case.pop("criterion_ids"),
            lambda item, case: case.update(basis="遗漏原文"),
        ):
            cycle = deepcopy(self.cycle)
            change(cycle["delegation"]["acceptance"][0], cycle["cases"][0])
            with self.subTest(change=change):
                report = cycle_quality.make_report(cycle, cycle["runs"][0])
                self.assertFalse(report["eligible"])
                self.assertIn("原文证据", str(report["blockers"]))
                self.assertNotIn("语义复核通过", report["markdown"])

    def test_correction_and_source_fallback_retain_the_rejected_drafts_as_audit_only(self):
        first, second = self.cycle["delegation"]["acceptance"]
        first.update(original_description="保存后回读旧标题", correction_reason="补充说明要求返回新标题")
        second.update(original_description="查询记录时，不显示保存时间。", fallback=True,
                      correction_reason="应显示 | 不应显示\n# <差异>", reason="已采用完整原文")
        original = deepcopy(self.cycle)
        report = cycle_quality.make_report(self.cycle, self.run)
        self.assertEqual(self.cycle, original)
        self.assertTrue(report["eligible"], report["blockers"])
        text = report["markdown"]
        self.assertIn("AC-001 | 自主纠错 | 保存后回读旧标题 | 补充说明要求返回新标题", text)
        self.assertIn("AC-002 | 查询记录时，应显示保存时间。 | 原文一致 · 已采用完整原文 | TC-B", text)
        self.assertIn(r"AC-002 | 原文回退 | 查询记录时，不显示保存时间。 | 应显示 \| 不应显示 \# &lt;差异&gt;", text)
        self.assertIn(f'{second["evidence"][0]["end"]} | 查询记录时，应显示保存时间。', text)
        self.assertNotIn("不显示", self.cycle["cases"][1]["basis"])

    def test_incomplete_fallback_or_unresolved_conflict_cannot_authorize_release(self):
        for change in (
            dict(verdict="unsupported"), dict(verdict="clarify"), dict(issue_kind="missing"),
            dict(correction_reason=" "), dict(original_description=None), dict(fallback=1),
            dict(verification="semantic", verdict="supported"), dict(verification="normalized"),
        ):
            with self.subTest(change=change):
                cycle = deepcopy(self.cycle)
                second = cycle["delegation"]["acceptance"][1]
                second.update(fallback=True, original_description="错误草稿", correction_reason="不符")
                second.update(change)
                report = cycle_quality.make_report(cycle, cycle["runs"][0])
                self.assertFalse(report["eligible"])
                self.assertIn("原文证据", str(report["blockers"]))
                self.assertNotIn("错误草稿", report["markdown"])

    def test_normalized_description_is_rechecked(self):
        d = self.cycle["delegation"]
        second = d["acceptance"][1]
        second["verification"] = "normalized"
        for description, valid in (("查询记录时, 应显示保存时间。", True), ("查询记录时，不显示保存时间。", False)):
            second["description"] = d["criteria"][1] = description
            self.assertEqual(cycle_quality.make_report(self.cycle, self.run)["eligible"], valid)

    def test_legacy_snapshots_need_neither_identifiers_nor_acceptance_records(self):
        del self.cycle["delegation"]["acceptance"]
        self.assertFalse(cycle_quality.make_report(self.cycle, self.run)["eligible"])
        for case in self.cycle["cases"]:
            del case["criterion_ids"]
        del self.cycle["delegation"]["repairs"]
        report = cycle_quality.make_report(self.cycle, self.run)
        self.assertTrue(report["eligible"])
        self.assertNotIn("验收条件与原文证据", report["markdown"])
