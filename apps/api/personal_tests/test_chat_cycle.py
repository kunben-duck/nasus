"""A chat request proposes work. A single user authorization starts an independent test cycle."""
from concurrent.futures import ThreadPoolExecutor
import unittest
from unittest.mock import patch

from apps.api.app.personal import agent_service, agent_store, cycle_store, node_store, provider
from apps.api.app.personal.storage import Conflict, Workspace, new_id
from apps.api.personal_tests import test_delegate_flow as fixture


class ChatCycleTests(unittest.TestCase):
    def setUp(self):
        self.f = f = fixture.DelegationTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.agent = agent_service.AgentService(f.ws)
        self.start = agent_store.Start(project="配送", message="请帮我全程测试以下需求。\n" + fixture.SOURCE)
        self.key = new_id()
        self.receipt = self.agent.dispatch(self.key, self.start, project=f.pid)
        self.tid, self.turn = self.receipt["id"], self.receipt["turn_id"]
        self.link = dict(task_id=self.tid, turn_id=self.turn)
        pin = self.original()["test_proposal"]
        self.command = cycle_store.Delegate(
            design_id=pin["design_id"], design_revision=pin["design_revision"], chat=self.link,
            url="http://127.0.0.1:8181/qa", authorized=True, browser_authorized=True, build="v1")

    def detail(self):
        with self.f.ws.transaction() as db:
            return agent_store.detail(db, self.tid)

    def original(self):
        return self.detail()["messages"][1]

    def message(self, text, **extra):
        cmd = agent_store.Message(revision=self.detail()["revision"], message=text, **extra)
        return self.agent.dispatch(new_id(), cmd, self.tid)

    def launch(self, key=None, **extra):
        command = self.command.model_copy(update=extra)
        self.f.id = self.f.service.dispatch(self.f.pid, command, key or new_id())["id"]
        return self.f.id

    def test_unapproved_request_is_local_idempotent_and_cannot_grant_itself_permissions(self):
        self.assertEqual(self.agent.dispatch(self.key, self.start, project=self.f.pid), self.receipt)
        self.assertFalse(self.agent.process_next())
        self.assertFalse(self.f.service.run_next())
        proposal = self.original()["test_proposal"]
        self.assertEqual(set(proposal), {"design_id", "design_revision"})
        self.assertEqual(self.f.ws.detail(proposal["design_id"])["requirement"], fixture.SOURCE)
        self.assertEqual(self.detail()["status"], "ready")
        self.message("测试进度如何？")
        self.assertIn("等待授权", self.detail()["messages"][-1]["content"])
        # A JSON-only analyst may not bypass the chat tools requirement on an ordinary turn.
        with self.assertRaisesRegex(Conflict, "工具调用"):
            self.message("帮我分析一下其他问题")
        for opt in ("authorized", "browser_authorized"):
            with self.assertRaises(Conflict):
                self.launch(**{opt: False})
        with self.f.ws.transaction() as db:
            self.assertFalse(cycle_store.summaries(db, self.f.pid))
        self.assertEqual(self.original()["test_proposal"], proposal)
        self.assertFalse(self.f.calls)
        self.f.visit.assert_not_called()

    def test_cross_project_wrong_turn_or_changed_requirement_cannot_authorize(self):
        f = self.f
        with f.ws.transaction(write=True) as db:
            db.execute("INSERT INTO designs(id,project_id,status,requirement) VALUES('alien',?,'draft',?)",
                       (f.other, fixture.SOURCE))
            db.execute("INSERT INTO designs(id,project_id,status,requirement) VALUES('other',?,'draft',?)",
                       (f.pid, fixture.SOURCE))
        for pid, values in [(f.other, dict(design_id="alien")), (f.pid, dict(design_id="other")),
                            (f.pid, dict(chat=self.link | dict(turn_id=new_id()))),
                            (f.pid, dict(chat=self.link | dict(task_id=new_id())))]:
            with self.subTest(pid=pid, values=values), self.assertRaises(Conflict):
                cmd = cycle_store.Delegate.model_validate(self.command.model_dump() | values)
                f.service.dispatch(pid, cmd, new_id())
        with f.ws.transaction(write=True) as db:
            db.execute("UPDATE designs SET revision=revision+1 WHERE id=?", (self.command.design_id,))
        with self.assertRaises(Conflict):
            self.launch()
        with self.assertRaises(Conflict):
            self.launch(design_revision=2)
        with f.ws.transaction() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM test_cycles").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM cycle_receipts").fetchone()[0], 0)
        self.assertNotIn("cycle_id", self.original()["test_proposal"])

    def test_concurrent_clicks_and_replays_start_only_one_cycle(self):
        keys = [new_id(), new_id()]
        def click(key):
            try:
                return self.f.service.dispatch(self.f.pid, self.command, key)["id"]
            except Conflict:
                return None
        with ThreadPoolExecutor(max_workers=2) as pool:
            ids = list(pool.map(click, keys))
        self.assertEqual(ids.count(None), 1)
        self.f.id = cid = next(i for i in ids if i)
        key = keys[ids.index(cid)]
        self.assertEqual(self.original()["test_proposal"]["cycle_id"], cid)
        self.assertEqual(self.launch(key), cid)
        with self.assertRaises(Conflict):
            self.launch(key, allow_writes=True)
        self.f.run_once("awaiting_signoff")
        self.assertEqual(self.launch(key), cid)
        self.assertFalse(self.f.service.run_next())
        self.f.visit.assert_called_once()

    def test_progress_belongs_to_originating_turn_even_during_an_unrelated_chat(self):
        f = self.f
        cid = self.launch()
        with f.ws.transaction(write=True) as db:
            db.execute("INSERT INTO agent_capabilities(model_id,tools,message) VALUES('a',1,'tested')")
        later = self.message("讨论另一个需求")
        initial = self.detail()
        self.assertEqual(initial["status"], "queued")
        def run_cycle(task):
            self.assertEqual(task["turn_id"], later["turn_id"])
            f.run_once("awaiting_signoff")
            self.assertEqual(self.detail()["status"], "running")
            return "新话题的回答"
        with patch.object(self.agent, "_turn", side_effect=run_cycle):
            self.assertTrue(self.agent.process_next())
        d = self.detail()
        self.assertEqual(len(d["messages"]), 4)
        self.assertIn("通过 1/1", d["messages"][1]["content"])
        self.assertEqual(d["messages"][-1]["content"], "新话题的回答")
        self.assertNotIn("test_proposal", d["messages"][-1])
        updates = [e for e in d["events"] if e["kind"] == "test.progress"]
        self.assertEqual({e["turn_id"] for e in updates}, {self.turn})
        for text in ("已排队", "评估需求", "规划测试点", "生成用例", "复核覆盖", "执行用例", "待人工签署"):
            self.assertTrue(any(text in e["text"] for e in updates), text)
        self.assertNotIn("127.0.0.1", str(d))
        self.assertNotIn("temporary-key", str(d))
        with Workspace(f.ws.path.parent).transaction() as db:
            detail = agent_store.detail(db, self.tid)
            self.assertEqual(detail["messages"][1]["test_proposal"]["cycle_id"], cid)
            rows = [e for e in node_store.events(db, self.tid) if e["turn_id"] == self.turn]
            self.assertEqual(rows[-1]["kind"], "activity.completed")
            self.assertEqual(agent_store.summaries(db, f.pid)[0]["test_status"], "awaiting_signoff")

    def test_asking_progress_mid_run_does_not_call_models_or_advance_any_test(self):
        f = self.f
        self.launch()
        def ask(phase, user, data):
            if phase == "planning":
                self.message("全程测试进度怎么样了？")
                self.assertIn("规划测试点", self.detail()["messages"][-1]["content"])
                f.visit.assert_not_called()
        f.hook = ask
        f.run_once("awaiting_signoff")
        self.message("测试结果如何？")
        self.assertIn("待人工签署", self.detail()["messages"][-1]["content"])
        self.assertEqual(f.calls, ["analysis", "planning", "generation", "review"])
        self.assertFalse(self.agent.process_next())
        f.visit.assert_called_once()

    def test_pause_clarification_retry_and_regression_preserve_one_binding(self):
        f = self.f
        original_id = self.original()["id"]
        cid = self.launch()
        f.action("pause")
        self.assertEqual(self.original()["test_proposal"]["status"], "paused")
        with f.ws.transaction() as db:
            self.assertEqual(node_store.events(db, self.tid)[-1]["kind"], "activity.waiting")
        f.action("resume")
        def ask(phase, user, data):
            if phase == "review" and f.calls.count("review") == 1:
                data.update(issues=["是否只覆盖配送？"])
        f.hook = ask
        f.run_once("blocked")
        self.assertIn("补充", self.original()["content"])
        f.visit.assert_not_called()
        f.action("clarify", note="本次只检查原需求中的一项。")
        f.visit.return_value = ("failed", "字段错误")
        f.run_once("waiting_fix")
        with f.ws.transaction() as db:
            self.assertEqual(node_store.events(db, self.tid)[-1]["kind"], "activity.waiting")
        first = self.original()["test_proposal"]
        self.assertFalse(first["report"]["eligible"])
        self.assertIn("验收条件 1 失败", self.original()["content"])
        f.action("regress", build="v2")
        self.assertIsNone(self.original()["test_proposal"]["report"])
        f.visit.return_value = ("passed", "已通过")
        result = f.run_once("awaiting_signoff")
        self.assertEqual(self.original()["id"], original_id)
        last = self.original()["test_proposal"]
        self.assertNotEqual(first["run_id"], last["run_id"])
        self.assertEqual(last["cycle_id"], cid)
        self.assertTrue(last["report"]["eligible"])
        self.assertIsNone(result["signature"])
        f.action("sign", name="测试人员", note="已审阅", report_id=result["runs"][-1]["report"]["id"])
        self.assertEqual(self.original()["test_proposal"]["status"], "released")
        self.assertIn("已人工签署", self.original()["content"])

    def test_awaiting_issue_does_not_emit_completion(self):
        self.launch(auto_bug=False)
        self.f.visit.return_value = ("failed", "字段错误")
        self.f.run_once("awaiting_issue")
        with self.f.ws.transaction() as db:
            self.assertEqual(node_store.events(db, self.tid)[-1]["kind"], "activity.waiting")

    def test_returned_cycle_publishes_waiting_after_the_original_report(self):
        self.launch()
        result = self.f.run_once("awaiting_signoff")
        self.f.action("return", note="需要补测", report_id=result["runs"][-1]["report"]["id"])
        with self.f.ws.transaction() as db:
            self.assertEqual(node_store.events(db, self.tid)[-1]["kind"], "activity.waiting")

    def test_uncertain_call_is_not_retried_by_a_chat_read(self):
        f = self.f
        self.launch()
        def fail(phase, user, data):
            raise provider.ModelError("未知状态", unknown=True)
        f.hook = fail
        f.run_once("blocked")
        self.message("现在测试到哪了？")
        self.assertIn("测试受阻", self.detail()["messages"][-1]["content"])
        self.assertFalse(self.agent.process_next())
        self.assertFalse(f.service.run_next())
        self.assertEqual(f.calls, ["analysis"])
        f.visit.assert_not_called()
        f.hook = lambda *args: None
        f.action("retry")
        f.run_once("awaiting_signoff")
        self.assertEqual(self.original()["test_proposal"]["report"]["passed"], 1)

    def test_stale_result_is_not_presented_as_current_in_chat(self):
        self.launch()
        self.f.run_once("awaiting_signoff")
        with self.f.ws.transaction(write=True) as db:
            db.execute("UPDATE designs SET revision=revision+1 WHERE id=?", (self.command.design_id,))
        self.assertEqual(self.original()["test_proposal"]["status"], "stale")
        self.message("现在全程测试进行到哪一步了？")
        self.assertIn("仅供历史参考", self.detail()["messages"][-1]["content"])
        self.f.visit.assert_called_once()

    def test_ordinary_controller_receives_only_aggregate_test_feedback(self):
        self.launch()
        self.f.run_once("awaiting_signoff")
        with self.f.ws.transaction(write=True) as db:
            db.execute("INSERT INTO agent_capabilities(model_id,tools,message) VALUES('a',1,'tested')")
        self.message("请根据上次结果给我下一步建议")
        response = dict(choices=[dict(message=dict(role="assistant", content="请审阅报告。"))])
        with patch("apps.api.app.personal.agent_model.post_chat", return_value=response) as model:
            self.assertTrue(self.agent.process_next())
        self.assertEqual(self.detail()["status"], "ready")
        prompt = str(model.call_args.args[2])
        self.assertIn("通过 1/1", prompt)
        self.assertNotIn("127.0.0.1", prompt)
        self.assertNotIn("temporary-key", prompt)
        self.assertNotIn("本轮范围和证据", prompt)
        self.f.visit.assert_called_once()

    def test_old_delegation_payload_keeps_original_receipt_and_has_no_chat_events(self):
        payload = self.command.model_dump()
        payload.pop("chat")
        plain = cycle_store.Delegate(**payload)
        self.assertEqual(plain.model_dump(), payload)
        self.f.id = self.f.service.dispatch(self.f.pid, plain, new_id())["id"]
        self.f.run_once("awaiting_signoff")
        self.assertNotIn("cycle_id", self.original()["test_proposal"])
        self.assertFalse(any(e["kind"] == "test.progress" for e in self.detail()["events"]))
