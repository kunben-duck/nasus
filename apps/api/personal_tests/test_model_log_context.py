"""Observe real personal worker boundaries. Only the HTTP service is simulated."""
import asyncio
import json
from pathlib import Path
import tempfile
from threading import Barrier
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import httpx

from apps.api.app.personal import (agent_service, agent_store, code_service, cycle_execution, cycle_reviews,
                                    cycle_ui_agent, cycle_ui_runner, delegate_flow, delegate_model, impact,
                                    provider, storage, workflow)
from apps.api.personal_tests.test_local_model_workspace import local, reply
from apps.api.personal_tests.test_node_stream import token


class ModelLogContext(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ws = storage.Workspace(self.home)
        self.logs = self.ws.model_logs
        self.agent = agent_service.AgentService(self.ws)
        self.send = self.enterContext(patch.object(httpx.HTTPTransport, "handle_request"))
        self.send.return_value = reply({"ok": True})
        self.ref = self.ws.add_model(local())
        with self.ws.transaction(write=True) as db:
            self.project = storage.project_id(db, "测试项目")
            db.execute("INSERT INTO agent_capabilities(model_id,tools,message) VALUES(?,1,'ok')", (self.ref,))

    def rows(self, **filters):
        return self.logs.list(**filters)["items"]

    def test_connect_and_rejected_probe_are_durable_even_without_a_task(self):
        successful, = self.rows(source="connect")
        self.assertEqual((successful["model_id"], successful["status"]), (self.ref, "success"))
        self.send.side_effect = [reply({"ok": False}), reply("仅有文字回复")]
        with self.assertRaises(provider.ModelError):
            self.ws.add_model(local("broken"))
        self.assertFalse(self.agent.probe(self.ref)["tools"])
        reopened = storage.Workspace(self.home)
        self.assertEqual(len(reopened.overview()["models"]), 1)
        failures = reopened.model_logs.list(status="error")["items"]
        self.assertEqual([row["source"] for row in failures], ["probe", "connect"])
        self.assertEqual(failures[0]["error_code"], "tool_probe")
        self.assertFalse(any(row["task_id"] for row in failures))

    def test_parallel_chat_and_join_use_exact_output_nodes(self):
        both = Barrier(2, timeout=10)

        def respond(request):
            body = json.loads(request.content)
            if not any(t["function"]["name"] == "task" for t in body["tools"]):
                both.wait()
            return httpx.Response(200, content=token("已核对", "stop"))

        self.send.side_effect = respond
        cmd = agent_store.Start(project="测试项目", message="核对需求", parallel_review=True)
        task = self.agent.dispatch("parallel", cmd)["id"]
        self.assertTrue(self.agent.process_next())
        calls = self.rows(task_id=task, source="chat")
        self.assertEqual(len(calls), 3)
        with self.ws.transaction() as db:
            nodes = {row["activity_id"]: row for row in db.execute(
                "SELECT * FROM agent_output WHERE task_id=? AND kind='activity.started'", (task,))}
        self.assertEqual({c["label"] for c in calls}, {"需求质量", "用例覆盖", "汇总并行结果"})
        for call in calls:
            node = nodes[call["activity_id"]]
            self.assertEqual(call["project_id"], self.project)
            self.assertEqual(call["model_id"], self.ref)
            for key in ("label", "turn_id", "run_id"):
                self.assertEqual(call[key], node[key])
            self.assertEqual(self.rows(task_id=task, activity_id=node["activity_id"]), [call])

    def test_generator_validation_failure_does_not_mark_the_controller(self):
        tool = dict(id="call", type="function", function=dict(name="design_tests", arguments="{}"))
        self.send.side_effect = [
            httpx.Response(200, json={"choices": [dict(finish_reason="tool_calls",
                message=dict(role="assistant", content="", tool_calls=[tool]))]}),
            reply("invalid-json"),
        ]
        command = agent_store.Start(project="测试项目", message="支持修改文章", intent="design")
        tid = self.agent.dispatch("design-task", command)["id"]
        self.assertTrue(self.agent.process_next())
        generated, controller = self.rows(task_id=tid)
        self.assertEqual((controller["status"], generated["status"]), ("success", "error"))
        self.assertEqual((generated["role"], generated["label"]), ("generator", "规划测试点"))
        self.assertNotEqual(controller["activity_id"], generated["activity_id"])

    def test_rejected_tool_is_diagnosed_outside_the_copied_graph_context(self):
        tool = dict(id="bad", type="function", function=dict(name="unsupported_tool", arguments="{}"))
        self.send.return_value = httpx.Response(200, json={"choices": [dict(
            finish_reason="tool_calls", message=dict(role="assistant", content="", tool_calls=[tool]))]})
        cmd = agent_store.Start(project="测试项目", message="帮助评估需求")
        tid = self.agent.dispatch("unsupported-tool", cmd)["id"]
        self.assertTrue(self.agent.process_next())
        failed, = self.rows(task_id=tid)
        self.assertEqual((failed["status"], failed["http_status"]), ("error", 200))
        self.assertIn("未授权的工具", failed["error"])

    def test_cycle_preparation_and_parallel_review_have_disjoint_nodes(self):
        run = dict(id="initial", triage_id="triage", results=[])
        cycle = dict(id="cycle", project_id=self.project, runs=[run], _model=self.ref,
                     _work={}, delegation=dict(answers=[]), parallel_review=True, cases=[])
        with self.ws.transaction(write=True) as db:
            db.execute("INSERT INTO test_cycles VALUES('cycle',?,1,'running','{}','now','now',NULL)", (self.project,))
        node = delegate_flow.Node(SimpleNamespace(ws=self.ws), cycle, "analyst", "需求质量与风险评估")
        self.send.side_effect = [reply(dict(summary="有明确预期", criteria=["提交成功"], questions=[], risks=[])),
                                 reply("通过"), reply("建议复核")]
        node.call(delegate_model.quality, "提交成功")
        events = []
        cycle_reviews.review(self.ws, cycle, run, lambda **e: events.append(e))
        ids = {e["activity_id"] for e in events}
        self.assertEqual(len(ids), 2)
        calls = self.rows(source="cycle", task_id=cycle["id"], run_id=run["id"])
        self.assertEqual(len(calls), 3)
        self.assertEqual({c["activity_id"] for c in calls}, ids | {node.ref[0]})
        self.assertTrue(all(c["turn_id"] == run["id"] and c["project_id"] == self.project for c in calls))

    def test_ui_invalid_and_truncated_decisions_follow_browser_worker(self):
        cycle = dict(id="cycle", project_id=self.project, runs=[dict(id="run")])
        nav = cycle_ui_agent.Navigator(self.ws, self.ref, None, lambda _: None)
        scope = SimpleNamespace(step=1, check=lambda: None)
        view = dict(goal="verify_new", target="", choices=["proceed", "stop"], controls=[],
                    recent=[], experience=[], state={}, feedback="")
        partial = dict(role="assistant", content='{"some_field":')
        self.send.side_effect = [reply(dict(action="proceed", id="not-listed")),
            httpx.Response(200, json={"choices": [dict(finish_reason="length", message=partial)]})]
        with cycle_execution.model_scope(self.ws, cycle, ("browser", "browser", "浏览器执行"), source="ui"):
            self.assertIsNone(asyncio.run(nav._request(scope, view)))
            with self.assertRaises(cycle_ui_runner._Unavailable):
                asyncio.run(nav._request(scope, view))
        calls = self.rows(source="ui", task_id="cycle", activity_id="browser", run_id="run")
        self.assertEqual([c["error_code"] for c in calls], ["unsafe_truncation", "invalid_decision"])
        self.assertTrue(all(c["model_id"] == self.ref and c["role"] == "controller" for c in calls))
        self.assertEqual(calls[0]["http_status"], 200)

    def test_queued_design_rejection_after_restart_and_code_advice(self):
        flow = workflow.Workflow(self.ws)
        item = flow.dispatch("request", workflow.Start(project="测试项目", requirement="支持修改文章", model_id=self.ref))
        self.send.side_effect = [reply("invalid-json"), reply("invalid-advice")]
        self.assertTrue(flow.process_next())
        with self.ws.transaction(write=True) as db:
            db.execute("INSERT INTO code_roots(id,project_id,path,identity,exclusions) VALUES('root',?,'','','')",
                       (self.project,))
            db.execute("INSERT INTO code_reports(id,root_id,args,fingerprint,state,body) "
                       "VALUES('report','root','','','done','{}')")
            db.execute("INSERT INTO code_advice(id,report_id,model_id,signature,state) "
                       "VALUES('job','report',?,'','unlocking')", (self.ref,))
        with patch.object(impact, "context", return_value={"changes": []}):
            code_service.CodeService(self.ws).process(dict(id="job", report_id="report", model_id=self.ref))
        self.assertTrue(workflow.Workflow(storage.Workspace(self.home)).process_next())
        design, = self.rows(source="design", task_id=item["id"], activity_id=item["job_id"])
        code, = self.rows(source="code", task_id="report", activity_id="job")
        self.assertEqual(design["error_code"], "validation")
        self.assertEqual(code["error_code"], "advice")
        self.assertEqual(code["project_id"], design["project_id"])
        self.assertEqual(self.send.call_count, 3)
