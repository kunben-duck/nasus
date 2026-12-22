"""Offline contracts for user requests that prepare, but never authorize, a cycle."""
import tempfile
import unittest
from pathlib import Path

from apps.api.app.personal import agent_proposal, agent_store as store
from apps.api.app.personal.agent_service import AgentService
from apps.api.app.personal.storage import Conflict, Workspace, encode, new_id, project_id

RULE = "GET /city?q=abc 返回城市列表和是否可用标志。"
EXTRA = "补充：未登录返回 401。"
REQUEST = "请帮我全程测试"


class IntentTests(unittest.TestCase):
    def test_only_direct_requests_in_the_command_are_eligible(self):
        for text in (REQUEST, "请直接执行测试", "根据上面的需求，帮我全程测试", "按刚才的需求跑一轮全程测试",
                     "请帮我对以下需求进行全程测试", REQUEST + "这条需求：" + RULE, RULE + "请执行测试用例。",
                     "帮我全程测试：删除失败，不执行下一步。", "帮我全程测试下单流程，创建成功后进入详情页",
                     "请按附件里的需求做全程测试"):
            with self.subTest(text=text):
                self.assertTrue(agent_proposal.requested(store.Inputs(message=text)))
        for text in ("你能帮我全程测试吗？", "怎么发起全程测试", "全程测试，怎么做？", "请不要全程测试",
                     "全程测试，先别执行", "仅设计用例，不执行测试", "只分析，帮我全程测试", "全程测试进度",
                     "查询执行测试结果", "请解释“帮我全程测试”", "示例：\n帮我全程测试", "给全程测试设计用例"):
            with self.subTest(text=text):
                self.assertFalse(agent_proposal.requested(store.Inputs(message=text)))
        self.assertTrue(agent_proposal.requested(store.Inputs(intent="delegate", message=RULE)))
        self.assertFalse(agent_proposal.requested(store.Inputs(intent="design", message=REQUEST)))
        self.assertFalse(agent_proposal.requested(store.Inputs(message="分析文档", document_text=REQUEST)))
        self.assertFalse(agent_proposal.requested(store.Inputs(message=REQUEST, source_id="legacy-document")))
        self.assertFalse(agent_proposal.requested(store.Action(action="stop", revision=1)))


class ProposalTests(unittest.TestCase):
    def setUp(self):
        self.ws = Workspace(Path(self.enterContext(tempfile.TemporaryDirectory())))
        self.service = AgentService(self.ws)
        with self.ws.transaction(write=True) as db:
            self.project = project_id(db, "城市")
            db.execute("INSERT INTO models VALUES('m','fixture','https://example.invalid/v1','offline',1,'now')")

    def send(self, message, task=None, project="城市", **options):
        if task:
            command = store.Message(message=message, revision=task["revision"], **options)
            result = self.service.dispatch(new_id(), command, task["id"])
        else:
            result = self.service.dispatch(new_id(), store.Start(project=project, message=message, **options))
        with self.ws.transaction() as db:
            return store.detail(db, result["id"])

    def proposal(self, task):
        self.assertEqual(task["status"], "ready")
        reply = task["messages"][-1]
        self.assertEqual(reply["role"], "assistant")
        self.assertIn("尚未执行", reply["content"])
        pin = reply["test_proposal"]
        self.assertEqual(set(pin), {"design_id", "design_revision"})
        return pin

    def brief(self, task):
        pin = self.proposal(task)
        with self.ws.transaction() as db:
            return db.execute("SELECT requirement FROM designs WHERE id=? AND revision=? AND project_id=?",
                              (pin["design_id"], pin["design_revision"], task["project_id"])).fetchone()[0]

    def ordinary(self, message):
        with self.ws.transaction(write=True) as db:
            db.execute("INSERT INTO agent_capabilities(model_id,tools,message) VALUES('m',1,'ok')")
        task = self.send(message)
        with self.ws.transaction(write=True) as db:
            store.state(db, task["id"], "ready")
            db.execute("""INSERT INTO agent_messages(id,task_id,turn_id,role,content)
                VALUES('a',?,?,'assistant','没有依据的模型回复，返回 500。')""", (task["id"], task["turn_id"]))
            return store.detail(db, task["id"])

    def test_local_proposals_share_only_identical_draft_in_current_project(self):
        first = self.send(REQUEST + "这条需求：" + RULE)
        self.assertEqual(self.brief(first), RULE)
        self.assertEqual(self.proposal(first), self.proposal(self.send(RULE, intent="delegate")))
        self.assertEqual(self.proposal(first), self.proposal(self.send(RULE + "请根据上述需求全程测试。")))
        self.assertNotEqual(self.proposal(first), self.proposal(self.send(RULE + REQUEST, project="其他")))
        self.assertFalse(self.service.process_next())
        with self.ws.transaction() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM designs WHERE status='draft'").fetchone()[0], 2)
            for table in ("agent_items", "agent_calls", "cases", "test_cycles"):
                self.assertFalse(db.execute(f"SELECT 1 FROM {table}").fetchone())

    def test_saved_revision_reused_and_supplement_preserves_only_user_answers(self):
        with self.ws.transaction(write=True) as db:
            db.execute("""INSERT INTO designs(id,project_id,requirement,status,revision,dialogue)
                          VALUES('r',?,?,'confirmed',3,?)""", (self.project, RULE,
                       encode([{"question": "返回 500 吗？", "answer": "空关键字返回空列表。"}])))
        ref = dict(kind="requirement", id="r", revision=3)
        expected = {"design_id": "r", "design_revision": 3}
        self.assertEqual(self.proposal(self.send(REQUEST, design_id="r", resources=[ref])), expected)
        self.assertEqual(self.proposal(self.send(REQUEST, resources=[ref])), expected)
        revised = self.send("请直接执行测试，" + EXTRA, design_id="r")
        self.assertEqual(self.brief(revised), RULE + "\n空关键字返回空列表。\n" + EXTRA)
        self.assertEqual(self.brief(self.send(EXTRA, resources=[ref], intent="delegate")), self.brief(revised))
        with self.ws.transaction() as db:
            self.assertEqual(db.execute("SELECT requirement FROM designs WHERE id='r'").fetchone()[0], RULE)
            self.assertEqual(db.execute("SELECT count(*) FROM designs").fetchone()[0], 2)
        with self.assertRaises(Conflict):
            self.send(REQUEST, resources=[ref | {"revision": 1}])
        with self.assertRaises(Conflict):
            self.send(REQUEST, design_id="r", project="其他")

    def test_document_and_current_text_are_both_included_repeated_upload_reuses_draft(self):
        with self.ws.transaction(write=True) as db:
            db.executemany("INSERT INTO sources(id,filename,digest,kind) VALUES(?,'r.md','aaa','document')",
                           [("d1",), ("d2",)])
        message = REQUEST + "这份文档，" + EXTRA
        task = self.send(message, source_id="d1", document_text=RULE)
        self.assertEqual(self.brief(task), RULE + "\n" + EXTRA)
        self.assertEqual(self.proposal(task), self.proposal(self.send(message, source_id="d2", document_text=RULE)))
        with self.ws.transaction() as db:
            self.assertEqual(db.execute("SELECT source_id FROM designs").fetchone()[0], "d1")
        shortcut = self.send("请帮我全程测试所附需求。", source_id="d1", document_text=RULE)
        self.assertEqual(self.brief(shortcut), RULE)

    def test_local_request_for_a_brief_accepts_the_next_user_rule_without_a_second_command(self):
        initial = self.send(REQUEST)
        self.assertIn("下一条", initial["messages"][-1]["content"])
        with self.ws.transaction() as db:
            self.assertEqual(db.execute("SELECT json_extract(progress,'$.awaiting_test_brief') FROM agent_work"
                                        " WHERE turn_id=?", (initial["turn_id"],)).fetchone()[0], 1)
        with self.assertRaisesRegex(Conflict, "授权区"):
            self.send("https://example.invalid/login", initial)
        current = self.send(RULE, initial)
        self.assertEqual(self.brief(current), RULE)
        self.assertEqual(len(current["messages"]), 4)
        self.assertFalse(self.service.process_next())
        with self.ws.transaction() as db:
            self.assertFalse(agent_proposal.continuation(db, current, store.Message(message=RULE, revision=1)))

    def test_local_request_for_a_brief_accepts_one_selected_requirement_or_one_document(self):
        source = self.send(REQUEST + "：" + RULE)
        reference = dict(kind="requirement", id=self.proposal(source)["design_id"], revision=1)
        selected = self.send("这条需求", self.send(REQUEST), resources=[reference])
        self.assertEqual(self.proposal(selected), self.proposal(source))
        with self.ws.transaction(write=True) as db:
            db.execute("INSERT INTO sources(id,filename,digest,kind) VALUES('d','r.md','abc','document')")
        document = self.send("见附件", self.send(REQUEST), source_id="d", document_text=RULE)
        self.assertEqual(self.brief(document), RULE)

    def test_awaiting_brief_does_not_capture_unrelated_or_later_turns(self):
        initial = self.send(REQUEST)
        with self.ws.transaction(write=True) as db:
            db.execute("INSERT INTO agent_capabilities(model_id,tools,message) VALUES('m',1,'ok')")
            for text in ("你好", "谢谢", "登录后显示首页吗？", "登录后应该显示什么", "请不要执行，" + RULE, "上面的需求是" + RULE,
                         "请帮我分析保存后应返回什么", "模型建议：" + RULE, "只生成用例，" + RULE):
                with self.subTest(text=text):
                    message = store.Message(message=text, revision=initial["revision"])
                    self.assertFalse(agent_proposal.continuation(db, initial, message))
        chat = self.send("你好", initial)
        self.assertEqual(chat["status"], "queued")
        with self.ws.transaction(write=True) as db:
            store.state(db, chat["id"], "ready")
            chat = store.detail(db, chat["id"])
        later = self.send(RULE, chat)
        self.assertEqual(later["status"], "queued")
        with self.ws.transaction() as db:
            self.assertFalse(db.execute("SELECT 1 FROM designs").fetchone())

    def test_only_explicit_immediate_previous_user_input_can_supply_evidence(self):
        previous = self.ordinary("需求：" + RULE)
        current = self.send("请直接执行测试，按上面这条需求。", previous)
        self.assertEqual(self.brief(current), RULE)
        missing = self.send(REQUEST, current)
        self.assertNotIn("test_proposal", missing["messages"][-1])
        self.assertIn("补充", missing["messages"][-1]["content"])
        self.assertNotIn("test_proposal", self.send("按上一轮需求全程测试", missing)["messages"][-1])

    def test_previous_assistant_message_and_questions_are_not_requirements(self):
        prior = self.ordinary("你能做什么？")
        result = self.send("按照刚才的需求，全程测试", prior)
        self.assertNotIn("test_proposal", result["messages"][-1])

    def test_only_the_body_of_a_previous_design_request_supplies_a_brief(self):
        prior = self.ordinary("请帮我根据以下需求设计测试用例：" + RULE)
        current = self.send("按上面的需求帮我全程测试，" + EXTRA, prior)
        self.assertEqual(self.brief(current), RULE + "\n" + EXTRA)

    def test_explicit_mode_cannot_turn_a_refusal_or_question_into_a_requirement(self):
        for text in ("请不要执行测试", "只生成测试用例", "你能帮我全程测试吗？"):
            task = self.send(text, intent="delegate")
            self.assertNotIn("test_proposal", task["messages"][-1])
        with self.ws.transaction() as db:
            self.assertFalse(db.execute("SELECT 1 FROM designs").fetchone())

    def test_fresh_proposal_never_copies_prior_cycle_and_rechecks_revision(self):
        prior = self.send(REQUEST + "：" + RULE)
        pin = self.proposal(prior)
        snapshot = pin | dict(cycle_id="cycle", run_id="run", status="running", stage="execution",
                              report=None, summary="正在执行")
        with self.ws.transaction(write=True) as db:
            db.execute("UPDATE agent_work SET progress=json_set(progress,'$.test_proposal',json(?)) WHERE turn_id=?",
                       (encode(snapshot), prior["turn_id"]))
        current = self.send("按上一轮需求帮我全程测试", prior)
        self.assertEqual(self.proposal(current), pin)
        with self.ws.transaction(write=True) as db:
            db.execute("UPDATE designs SET revision=revision+1")
        stale = self.send("按刚才的需求全程测试", current)
        self.assertNotIn("test_proposal", stale["messages"][-1])
        self.assertIn("版本", stale["messages"][-1]["content"])

    def test_comparison_unrelated_reference_and_multiple_requirements_are_not_ignored(self):
        one = self.send(REQUEST + "：" + RULE)
        two = self.send(REQUEST + "：" + EXTRA)
        refs = [dict(kind="requirement", id=self.proposal(t)["design_id"]) for t in (one, two)]
        for options in (dict(comparison={"kind": "workspace"}), dict(resources=refs),
                        dict(resources=[{"kind": "conversation", "id": one["id"]}])):
            task = self.send(REQUEST + "：" + RULE, **options)
            self.assertNotIn("test_proposal", task["messages"][-1])
            self.assertIn("比较范围", task["messages"][-1]["content"])

    def test_current_credentials_and_entry_urls_roll_back_even_with_a_separate_document(self):
        with self.ws.transaction(write=True) as db:
            db.execute("INSERT INTO sources(id,filename,digest,kind) VALUES('d','r.md','abc','document')")
        for text, document in (("https://example.invalid/test", RULE), (RULE, "密码：test"),
                               ("token=fixture", RULE), (RULE, "HTTPS://example.invalid/")):
            with self.assertRaisesRegex(Conflict, "授权区"):
                self.send(REQUEST + "：" + text, source_id="d", document_text=document)
        with self.ws.transaction() as db:
            for table in ("agent_messages", "agent_work", "agent_tasks", "designs", "commands"):
                self.assertFalse(db.execute(f"SELECT 1 FROM {table}").fetchone())

    def test_revoked_code_root_blocks_both_direct_references_and_prior_user_turns(self):
        prior = self.send(REQUEST + "：" + RULE)
        with self.ws.transaction(write=True) as db:
            db.execute("""INSERT INTO code_roots(id,project_id,path,identity,exclusions,active)
                          VALUES('root',?,'/fixture','fixture','',0)""", (self.project,))
            db.execute("INSERT INTO agent_sources VALUES(?,'root')", (prior["id"],))
        with self.assertRaisesRegex(Conflict, "撤销"):
            self.send(REQUEST, design_id=self.proposal(prior)["design_id"])
        with self.assertRaisesRegex(Conflict, "撤销"):
            self.send("根据刚才的需求全程测试", prior)
