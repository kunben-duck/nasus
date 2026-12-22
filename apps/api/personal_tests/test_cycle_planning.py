"""Local interpretation, opt-in model boundary, coverage, and frozen plans."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from apps.api.app.personal import cycle_planning, cycle_ui, node_output, provider
from apps.api.app.personal.storage import Workspace


class Planning(unittest.TestCase):
    def setUp(self):
        self.ws = Workspace(Path(self.enterContext(tempfile.TemporaryDirectory())))
        with self.ws.transaction(write=True) as db:
            db.execute("INSERT INTO models VALUES('m','分析','https://example.com/v1','test',1,'now')")
        self.enterContext(patch.object(self.ws.model_keys, "get", return_value="private-key"))
        self.transport = self.enterContext(patch("apps.api.app.personal.agent_model.post_chat"))
        self.cycle = {"_model": "m", "entry_path": "/private/app?mode=demo#/city", "model_planning": True}
        self.case = dict(steps=[], content=dict(title="内部配送规则", precondition="无需登录", steps=[
            dict(action="轻触『查询』以核对配送范围", expected="页面显示『可配送』")]))
        self.steps = [dict(source_step=1, action="click", selector="查询"),
                      dict(source_step=1, action="expect_text", value="可配送")]
        self.events = []

    def prepare(self):
        return cycle_planning.prepare(self.ws, self.cycle, self.case, self.events.append)

    def reply(self, steps, **extra):
        message = dict(role="assistant", content=json.dumps({"steps": steps}, ensure_ascii=False), **extra)
        return dict(choices=[dict(message=message, finish_reason="stop")])

    def test_model_only_receives_approved_steps_and_announces_action_then_reuses_plan(self):
        def answer(url, key, body):
            self.assertTrue({"max_tokens", "max_completion_tokens", "max_output_tokens"}.isdisjoint(body))
            self.assertTrue(body["stream"])
            self.assertNotIn("tools", body)
            self.assertEqual(json.loads(body["messages"][1]["content"]), {"steps": self.case["content"]["steps"]})
            self.assertNotIn("/private", str(body))
            node_output.delta("private-key 模型内容")
            return self.reply(self.steps)

        self.transport.side_effect = answer
        steps, source, reason = self.prepare()
        self.assertEqual((source, reason), ("model", ""))
        self.assertEqual([s["action"] for s in steps], ["open", "click", "expect_text"])
        self.assertEqual(steps[0]["path"], self.cycle["entry_path"])
        self.assertEqual(self.events.count("正在规划浏览器操作步骤"), 1)
        self.assertNotIn("个字符", str(self.events))
        self.assertNotIn("private-key", str(self.events))
        self.assertNotIn("模型内容", str(self.events))
        self.case.update(steps=steps, plan_source=source)
        self.assertEqual(self.prepare(), (steps, source, reason))
        self.transport.assert_called_once()

    def test_no_external_request_for_opt_out_credentials_or_local_success(self):
        self.cycle["model_planning"] = False
        self.assertEqual(self.prepare()[1], "unresolved")
        self.cycle["model_planning"] = True
        step = self.case["content"]["steps"][0]
        step.update(action="填写密码")
        self.assertEqual(self.prepare()[1], "unresolved")
        step.update(action="点击『查询』", expected="查询按钮禁用")
        steps, source, _ = self.prepare()
        self.assertEqual(source, "local")
        self.assertEqual(steps[-1]["action"], "expect_disabled")
        self.transport.assert_not_called()

    def test_missing_extra_changed_and_tool_actions_are_rejected(self):
        for candidate in (self.steps[:1], self.steps + self.steps, [dict(self.steps[0], selector="提交"), self.steps[1]],
                          [self.steps[0], dict(self.steps[1], value="不可配送")]):
            with self.subTest(candidate=candidate):
                self.transport.return_value = self.reply(candidate)
                self.assertEqual(self.prepare()[:2], ([], "unresolved"))
        self.transport.return_value = self.reply(self.steps, tool_calls=[
            dict(type="function", id="f", function=dict(name="other", arguments="{}"))])
        self.assertEqual(self.prepare()[:2], ([], "unresolved"))

    def test_unknown_is_not_retried(self):
        self.transport.side_effect = provider.ModelError("private-key", unknown=True)
        steps, source, reason = self.prepare()
        self.assertEqual((steps, source), ([], "unresolved"))
        self.assertIn("可能已计费", reason)
        self.assertNotIn("private-key", reason)
        self.transport.assert_called_once()

    def test_entry_routes_retain_local_paths_but_omit_query_from_evidence(self):
        origin, path = cycle_ui.entry_url("http://localhost:8080/app?a=b#/city?tab=1")
        self.assertEqual((origin, path), ("http://127.0.0.1:8080", "/app?a=b#/city?tab=1"))
        self.assertEqual(cycle_ui.logical_path(dict(action="open", path=path)), "/app#/city")
        for url in ("http://localhost/", "https://user@example.com/", "https://qa.example.com/#/a?token=x",
                    "https://qa.example.com/#//elsewhere", "http://127.0.0.1:0/a", "file:///tmp/a"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                cycle_ui.entry_url(url)
