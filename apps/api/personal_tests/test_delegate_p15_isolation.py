"""Scenario-level dependency and partial execution contracts, without model or browser I/O."""
import unittest

from apps.api.app.personal import delegate_acceptance, delegate_decisions, delegate_dependencies

GET = "GET /item/1 返回 HTTP 200，available = true。"
ANOTHER = "GET /item/10 返回 HTTP 200。"
QUERY = "查询后页面显示“已就绪”。"
UPLOAD = "如果已有会话，上传文件后保存原标题。"


def cycle(*rules, header="", writes=False):
    requirement = "\n".join([header, *rules]).strip()
    cards, _ = delegate_acceptance.prepare(requirement, rules, [], retry=True)
    d = dict(requirement=requirement, criteria=list(rules), acceptance=cards, p7=True, answers=[])
    return dict(delegation=d, allow_writes=writes, entry_path="/")


def isolate(item, *blocked):
    pending = [dict(criteria=[key], question=key + " · 执行器暂时不支持此操作。") for key in blocked]
    rows = delegate_decisions.independent_subset(item, pending, derive=True)
    return [row["source"] for row in rows]


class ScenarioDependencies(unittest.TestCase):
    def test_dependent_chain_and_unrelated_condition_do_not_block_get(self):
        item = cycle(UPLOAD, "根据 AC-001 的结果继续生成标题。", "使用上一步结果提交。", GET,
                     header="# 会话标题验收\n## 业务规则")
        self.assertEqual(isolate(item, "AC-001"), [GET])
        d = item["delegation"]
        scenes = d["scenarios"]
        self.assertEqual([s["status"] for s in scenes], ["blocked", "dependent", "dependent", "ready"])
        self.assertEqual(scenes[1]["depends_on"], ["AC-001"])
        self.assertEqual(scenes[2]["depends_on"], ["AC-002"])
        self.assertIn("AC-002", scenes[2]["reason"])
        self.assertTrue(delegate_acceptance.valid(d))

    def test_repeated_partition_retains_ids_gaps_and_reasons(self):
        item = cycle(GET, UPLOAD, ANOTHER, QUERY)
        self.assertEqual(isolate(item, "AC-002"), [GET, ANOTHER, QUERY])
        d = item["delegation"]
        reason = d["scenarios"][1]["reason"]
        self.assertEqual(isolate(item, "AC-001"), [ANOTHER, QUERY])
        self.assertEqual([r["card"]["id"] for r in d["deferred_criteria"]], ["AC-001", "AC-002"])
        self.assertEqual(d["scenarios"][1]["reason"], reason)
        self.assertTrue(delegate_acceptance.valid(d))
        self.assertEqual([s["status"] for s in delegate_dependencies.analyze(item)],
                         ["blocked", "blocked", "ready", "ready"])

    def test_distinguish_exact_target_and_shared_control(self):
        item = cycle(GET, ANOTHER, "POST /item/1 请求体 {} 返回 HTTP 200。", QUERY,
                     "点击“查询”按钮，页面不显示“已就绪”。")
        self.assertEqual(isolate(item, "AC-003", "AC-005"), [ANOTHER])
        scenes = item["delegation"]["scenarios"]
        self.assertEqual([scenes[i]["code"] for i in (0, 3)], ["shared_target", "shared_target"])
        self.assertEqual(scenes[0]["depends_on"], ["AC-003"])
        self.assertEqual(scenes[3]["depends_on"], ["AC-005"])

    def test_no_mutation_or_write_enabled_browser_executed_in_partial_scope(self):
        item = cycle(GET, QUERY, "POST /draft 请求体 {} 返回 HTTP 200。", UPLOAD, writes=True)
        self.assertEqual(isolate(item, "AC-004"), [GET])
        self.assertTrue(item["allow_writes"])
        self.assertEqual([s["status"] for s in item["delegation"]["scenarios"]],
                         ["ready", "blocked", "blocked", "blocked"])
        item = cycle(UPLOAD, "点击“保存”按钮，页面显示“已提交”。", GET)
        self.assertEqual(isolate(item, "AC-001"), [GET])

    def test_bind_numbered_scenarios_by_name_and_ignore_quotes(self):
        item = cycle("场景03：上传后标题保持。", "场景02：根据场景03生成标题。",
                     "点击“查询”按钮，页面显示“AC-001 场景03”。", "AC-004：根据第 2 条验收条件执行。")
        scenes = delegate_dependencies.analyze(item)
        self.assertEqual([s["depends_on"] for s in scenes], [[], ["AC-001"], [], ["AC-002"]])
        self.assertTrue(all(s["status"] == "ready" for s in scenes))

    def test_leading_reference_is_not_a_label_and_endpoint_values_are_not_prerequisites(self):
        item = cycle(GET, "AC-001 执行后上传文件。", "GET /next?type=AC-003 返回 HTTP 200。")
        item["delegation"]["requirement"] = "场景10：" + item["delegation"]["requirement"]
        scenes = delegate_dependencies.analyze(item)
        self.assertEqual([s["depends_on"] for s in scenes], [[], ["AC-001"], []])
        self.assertEqual(isolate(item, "AC-002"), [GET, "GET /next?type=AC-003 返回 HTTP 200。"])

    def test_cycle_and_missing_reference_are_local(self):
        item = cycle("根据 AC-002 决定标题。", "依赖 AC-001。", "依赖 AC-999。", "重复上一步。", GET)
        scenes = delegate_dependencies.analyze(item)
        self.assertEqual([s["code"] for s in scenes], [
            "dependency_cycle", "dependency_cycle", "dependency_unknown", "dependency_blocked", "ready"])
        self.assertEqual(isolate(item, "AC-001", "AC-002", "AC-003"), [GET])

    def test_dependency_notes_in_original_or_answers_are_not_blanket_exclusions(self):
        note = "AC-002 依赖 AC-001，前置失败时不执行。"
        item = cycle(GET, ANOTHER, UPLOAD, header=note)
        self.assertEqual(isolate(item, "AC-003"), [GET, ANOTHER])
        self.assertEqual(item["delegation"]["scenarios"][1]["depends_on"], ["AC-001"])
        item = cycle(GET, ANOTHER, QUERY)
        item["delegation"]["answers"] = ["仅在 AC-001 通过后才执行 AC-002。"]
        self.assertEqual(isolate(item, "AC-001"), [QUERY])
        self.assertEqual(item["delegation"]["scenarios"][1]["status"], "dependent")
        for other in ("示例：" + note, "示例：\n" + note, "“" + note + "”", "AC-002 不依赖 AC-001。"):
            scenes = delegate_dependencies.analyze(cycle(GET, ANOTHER, header=other + "\n验收条件："))
            self.assertEqual([s["depends_on"] for s in scenes], [[], []])

    def test_ordered_read_keeps_full_basis_and_only_survives_with_its_prerequisite(self):
        sequence = "仅在AC-001 验证通过后，" + ANOTHER
        item = cycle(GET, sequence, UPLOAD)
        self.assertEqual(isolate(item, "AC-003"), [GET, sequence])
        self.assertEqual(item["delegation"]["scenarios"][1]["depends_on"], ["AC-001"])
        self.assertTrue(delegate_acceptance.valid(item["delegation"]))
        item = cycle(GET, sequence, QUERY)
        self.assertEqual(isolate(item, "AC-001"), [QUERY])
        self.assertEqual(item["delegation"]["scenarios"][1]["status"], "dependent")
        item = cycle(GET, sequence.replace("AC-001", "AC-999"), UPLOAD)
        self.assertEqual(isolate(item, "AC-003"), [GET])
        self.assertEqual(item["delegation"]["scenarios"][1]["code"], "dependency_unknown")

    def test_scoped_exclusions_can_be_separated_but_global_or_unassigned_constraints_cannot(self):
        item = cycle(GET, QUERY, UPLOAD)
        item["delegation"].update(answers=["明确排除"],
                                  decisions=[dict(status="excluded", answer="明确排除", criteria=["AC-002"])])
        self.assertEqual(isolate(item, "AC-003"), [GET])
        self.assertEqual(item["delegation"]["scenarios"][1]["code"], "scope_excluded")
        for restriction in ("所有场景必须先完成会话上传。", "禁止执行。", "前置条件：需上传成功。"):
            with self.subTest(restriction=restriction):
                item = cycle(GET, UPLOAD, header=restriction)
                self.assertEqual(isolate(item, "AC-002"), [])
                self.assertEqual(item["delegation"]["criteria"], [GET, UPLOAD])
                self.assertNotIn("deferred_criteria", item["delegation"])
                self.assertEqual(item["delegation"]["scenarios"][0]["code"], "scope_uncertain")

    def test_grounded_model_row_can_survive_but_extra_action_cannot(self):
        rule = "用户点击“查询”按钮，页面显示“已就绪”。"
        item = cycle(rule, UPLOAD)
        row = dict(source=rule, point="已校对的查询", content=dict(title="已校对的查询", precondition="",
                   steps=[dict(action="点击“查询”按钮", expected="页面显示“已就绪”")]))
        item["_work"] = {"rows": [row]}
        pending = [dict(criteria=["AC-002"], question="上传步骤不支持。")]
        self.assertEqual(delegate_decisions.independent_subset(item, pending, derive=True), [row])
        item = cycle(rule, UPLOAD)
        row["content"]["steps"][0]["action"] = "点击“提交”按钮"
        item["_work"] = {"rows": [row]}
        rows = delegate_decisions.independent_subset(item, pending, derive=True)
        self.assertFalse(any("提交" in case["content"]["steps"][0]["action"] for case in rows))

    def test_unbound_and_clipped_scope_never_admits(self):
        item = cycle(GET, UPLOAD)
        self.assertFalse(delegate_decisions.independent_subset(item, [dict(criteria=[], question="业务范围待确认。")]))
        item["delegation"]["requirement"] = "如果之前上传成功，" + GET + "\n" + UPLOAD
        self.assertFalse(isolate(item, "AC-002"))
        self.assertNotIn("deferred_criteria", item["delegation"])

    def test_admission_never_rebuilds_or_guesses_an_unreviewed_replacement(self):
        item = cycle(GET, ANOTHER, QUERY)
        item["delegation"]["stage"] = "admission"
        item["_work"] = dict(rows=[
            dict(source=GET, content=dict(title="已核对", precondition="", steps=[
                dict(action="GET /item/1", expected="返回 HTTP 200，available = true")])),
            dict(source=ANOTHER, content=dict(title="不同预期", precondition="", steps=[
                dict(action="GET /item/10", expected="返回 HTTP 404")]))])
        self.assertEqual(isolate(item, "AC-003"), [GET])
        self.assertEqual(item["delegation"]["scenarios"][1]["status"], "blocked")
