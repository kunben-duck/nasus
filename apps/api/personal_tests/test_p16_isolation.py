"""Partial execution is a scoped subset, never an implicit extension of a user grant."""
import unittest

from apps.api.app.personal import delegate_acceptance, delegate_dependencies, delegate_http
from apps.api.personal_tests.test_delegate_p15_isolation import GET, QUERY, cycle, isolate

DRAFT = 'POST /draft 请求体 {"name":"nasus"} 返回 HTTP 201，ok = true。'
FORM = '在“名称”输入框填写“小明”，点击“保存”按钮，页面显示“已提交”。'
UPLOAD = '已有会话，仅上传“预算.v2.xlsx”，会话标题保持不变。'
DOWNLOAD = '点击“导出”按钮，下载“报告.xlsx”。'
CHAT = '依次发送“你好”、“回款计划”，会话标题不超过50个字符。'
GAP = '如果服务异常，请核对日志。'


def authorized(*rules, **options):
    item = cycle(*rules, writes=True, **options)
    item.update(authorized=True, browser_authorized=True)
    return item


class WriteIsolation(unittest.TestCase):
    def test_literal_writes_keep_payload_expected_type_and_scope(self):
        for method in ("POST", "PUT", "PATCH"):
            rule = DRAFT.replace("POST", method)
            item = authorized(GET, rule, GAP)
            d = item["delegation"]
            rows = delegate_dependencies.select(item, [dict(criteria=["AC-003"], question="缺少日志")], derive=True)
            self.assertEqual([r["source"] for r in rows], [GET, rule])
            steps = delegate_http.plan(rows[1]["content"], rule, allow_writes=True, requirement=d["requirement"])
            self.assertEqual(steps, [dict(method=method, path="/draft", body={"name": "nasus"},
                                          status=201, field="ok", expected=True)])
            self.assertIs(steps[0]["expected"], True)
            self.assertEqual([s["access"] for s in d["scenarios"][:2]], ["read", "write"])
            self.assertTrue(delegate_dependencies.has_writes(d))
            self.assertTrue(delegate_acceptance.valid(d))

    def test_deterministic_ui_actions_are_classified_after_compilation(self):
        for rule in (UPLOAD, CHAT, FORM, '拖动“卡片”到“归档”，页面显示“已归档”。',
                     '在“消息”输入框按回车，页面显示“已提交”。'):
            with self.subTest(rule=rule):
                item = authorized(rule, DOWNLOAD, QUERY, GAP)
                self.assertEqual(isolate(item, "AC-004"), [rule, DOWNLOAD, QUERY])
                d = item["delegation"]
                self.assertEqual([s["access"] for s in d["scenarios"][:3]], ["write", "read", "read"])
                self.assertTrue(delegate_dependencies.has_writes(d))
                self.assertEqual(isolate(item, "AC-001"), [DOWNLOAD, QUERY])
                self.assertFalse(delegate_dependencies.has_writes(d))
                self.assertEqual([r["card"]["id"] for r in d["deferred_criteria"]], ["AC-001", "AC-004"])

    def test_readonly_keeps_the_download_and_never_runs_a_mutation(self):
        item = authorized(GET, DRAFT, FORM, CHAT, DOWNLOAD, GAP)
        item["allow_writes"] = False
        self.assertEqual(isolate(item, "AC-006"), [GET, DOWNLOAD])
        for s in item["delegation"]["scenarios"][1:4]:
            self.assertIn("未授权", s["reason"])
            self.assertTrue(s["suggestion"])
        item = authorized(GET, DRAFT, FORM, GAP)
        item["browser_authorized"] = False
        self.assertEqual(isolate(item, "AC-004"), [GET, DRAFT])
        self.assertEqual(item["delegation"]["scenarios"][2]["code"], "browser_denied")
        item = authorized(DRAFT, FORM, GAP)
        item["authorized"] = False
        self.assertFalse(isolate(item, "AC-003"))

    def test_shared_write_targets_with_blocked_or_ready_peers_are_not_independent(self):
        pairs = [
            (DRAFT, "GET /dr%61ft/?q=1 返回 HTTP 200。"),
            (DRAFT, "GET /draft/1 返回 HTTP 200。"),
            (DRAFT, 'PUT /draft 请求体 {"ok":1} 返回 HTTP 200。'),
            (FORM, '点击“保存”按钮，页面显示“已更新”。'),
            (FORM, '在“名称”输入框填写“小红”，页面显示“已选择”。'),
            (CHAT, UPLOAD),
            (UPLOAD, '点击“导出”按钮，下载“预算.v2.xlsx”。'),
        ]
        for first, second in pairs:
            for blocked in ("AC-003", "AC-004"):
                with self.subTest(first=first, second=second, blocked=blocked):
                    item = authorized(GET, first, second, GAP)
                    self.assertEqual(isolate(item, blocked, "AC-004"), [GET])
                    scene = item["delegation"]["scenarios"][1]
                    self.assertEqual(scene["code"], "shared_target")
                    self.assertIn("AC-003", scene["reason"])

    def test_neither_parent_nor_child_write_can_be_detached(self):
        for note in ("AC-002 依赖 AC-001。", "AC-001 依赖 AC-002。", "AC-003 依赖 AC-002。"):
            with self.subTest(note=note):
                item = authorized(GET, DRAFT, GAP, header=note)
                result = isolate(item, "AC-003")
                self.assertNotIn(DRAFT, result)
                scene = item["delegation"]["scenarios"][1]
                self.assertEqual(scene["code"], "write_dependency")
                self.assertTrue(scene["suggestion"])
        item = authorized(DRAFT, "以上一步结果为准。", GET)
        self.assertEqual(isolate(item, "AC-002"), [GET])

    def test_sensitive_unsupported_global_or_uncertain_context_never_becomes_a_write(self):
        for rule in ("POST /draft 返回 HTTP 200。", "POST //other/draft 请求体 {} 返回 HTTP 201。",
                     "POST /payment 请求体 {} 返回 HTTP 201。", "DELETE /draft 请求体 {} 返回 HTTP 200。",
                     "点击“删除”按钮，页面显示“成功”。", "点击“立即购买”按钮，页面显示“已下单”。"):
            with self.subTest(rule=rule):
                item = authorized(rule, GAP)
                self.assertEqual(isolate(item, "AC-002"), [])
                self.assertNotIn("deferred_criteria", item["delegation"])
                for scene in item["delegation"]["scenarios"]:
                    self.assertNotEqual(scene["status"], "ready")
                    self.assertTrue(scene["reason"] and scene["suggestion"])
        for header in ("只读模式。", "本轮禁止任何写入。", "禁止创建草稿。", "所有操作必须先完成准备。"):
            item = authorized(DRAFT, GAP, header=header)
            self.assertEqual(isolate(item, "AC-002"), [])
        item = authorized(UPLOAD, GAP)
        pending = [dict(criteria=["AC-002"], question="已有会话的标题是否还应保留？")]
        self.assertFalse(delegate_dependencies.select(item, pending, derive=True))

    def test_admission_rejects_changed_typed_payload_without_replacement(self):
        item = authorized(GET, DRAFT, GAP)
        item["delegation"]["stage"] = "admission"
        item["_work"] = dict(rows=[
            dict(source=GET, content=delegate_http.explicit_read(GET, GET, GET)),
            dict(source=DRAFT, content=dict(title="创建草稿", precondition="", steps=[
                dict(action='POST /draft 请求体 {"name":"other"}', expected="HTTP 201，ok = true")]))])
        self.assertEqual(isolate(item, "AC-003"), [GET])
        scene = item["delegation"]["scenarios"][1]
        self.assertIn("不一致", scene["reason"])
        self.assertNotIn("other", scene["reason"])

    def test_partition_never_reschedules_a_possibly_issued_write(self):
        item = authorized(DRAFT, GAP)
        item["runs"] = [dict(case_ids=["pending"], results=[])]
        self.assertFalse(isolate(item, "AC-002"))
        scene = item["delegation"]["scenarios"][0]
        self.assertEqual(scene["code"], "execution_started")
        self.assertIn("不会", scene["suggestion"])
