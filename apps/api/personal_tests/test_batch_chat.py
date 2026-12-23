"""Batch proposals stay local until a single, version-pinned authorization."""
import unittest

from fastapi.testclient import TestClient

from apps.api.app.personal import agent_service, agent_store, cycle_batches, cycle_store, node_store
from apps.api.app.personal.api import create_app
from apps.api.app.personal.storage import Conflict, new_id
from apps.api.personal_tests import test_delegate_flow as fixture


class BatchChatTests(unittest.TestCase):
    def setUp(self):
        self.f = f = fixture.DelegationTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.agent = agent_service.AgentService(f.ws)
        with f.ws.transaction(write=True) as db:
            for identifier in ("second", "third"):
                db.execute("INSERT INTO designs(id,project_id,status,requirement) VALUES(?,?,'draft',?)",
                           (identifier, f.pid, fixture.SOURCE + "\n补充规则待确认。"))
        self.refs = [dict(kind="requirement", id=i, revision=1) for i in ("req", "second")]
        self.pins = [dict(design_id=r["id"], design_revision=r["revision"]) for r in self.refs]
        self.target = dict(authorized=True, browser_authorized=True, url="http://127.0.0.1:8181/qa")

    def send(self, message="请帮我批量测试这些需求并生成汇总报告。", **kwargs):
        command = agent_store.Start(project="配送", message=message, resources=kwargs.pop("resources", self.refs),
                                    **kwargs)
        response = self.agent.dispatch(new_id(), command, project=self.f.pid)
        self.link = dict(task_id=response["id"], turn_id=response["turn_id"])
        return self.detail()["messages"][-1]

    def detail(self):
        with self.f.ws.transaction() as db:
            return agent_store.detail(db, self.link["task_id"])

    def ask(self, text, **kwargs):
        message = agent_store.Message(message=text, revision=self.detail()["revision"], **kwargs)
        self.agent.dispatch(new_id(), message, self.link["task_id"])
        return self.detail()["messages"][-1]

    def launch(self, requirements=None, key=None):
        command = cycle_batches.Batch(requirements=requirements or self.pins, chat=self.link, **self.target)
        return self.f.service.dispatch(self.f.pid, command, key or new_id())["id"]

    def test_pure_reference_selection_keeps_versions_and_requires_explicit_authorization(self):
        for text in ("请帮我全程测试。", "请帮我批量测试这些需求并生成汇总报告。", "请针对这 2 条需求执行全程测试",
                     "一次性测试多个需求", "请批量执行测试", "一次性针对多个需求进行测试闭环"):
            with self.subTest(text=text):
                reply = self.send(text)
                self.assertIn("尚未执行", reply["content"])
                self.assertEqual(reply["test_proposal"]["requirements"], self.pins)
                self.assertIn("等待授权", self.ask("批量测试进度如何？")["content"])
        self.send("请帮我全程测试。", resources=[])
        continuation = self.ask("这两条需求", resources=self.refs)
        self.assertEqual(continuation["test_proposal"]["requirements"], self.pins)
        self.assertNotIn("test_proposal", self.ask("按上一轮需求帮我全程测试"))
        self.assertFalse(self.agent.process_next())
        self.assertFalse(self.f.service.run_next())
        self.assertFalse(self.f.calls)

    def test_batch_does_not_expand_ordinary_model_context_or_join_long_briefs(self):
        refs = []
        with self.f.ws.transaction(write=True) as db:
            db.execute("INSERT INTO agent_capabilities(model_id,tools,message) VALUES('a',1,'ok')")
            for i in range(20):
                identifier = new_id()
                db.execute("INSERT INTO designs(id,project_id,status,requirement) VALUES(?,?,'draft',?)",
                           (identifier, self.f.pid, fixture.SOURCE + str(i) * 5000))
                refs.append(dict(kind="requirement", id=identifier, revision=1))
        with self.assertRaisesRegex(Conflict, "最多引用 8"):
            self.send("请总结需求", resources=refs)
        reply = self.send(resources=refs)
        self.assertEqual(len(reply["test_proposal"]["requirements"]), 20)
        self.assertFalse(self.f.calls)
        with self.f.ws.transaction() as db:
            size = db.execute("SELECT length(inputs) FROM agent_work WHERE task_id=?", (self.link["task_id"],)).fetchone()
            self.assertLess(size[0], 10000)

    def test_mixed_sources_extra_instructions_and_stale_selections_never_start(self):
        for message, extra in (
                ("请帮我全程测试，另需验证首页。", {}),
                ("帮我批量测试", dict(design_id="third")),
                ("请帮我全程测试", dict(comparison={"kind": "workspace"})),
                ("只分析，先不要执行批量测试", dict(intent="delegate"))):
            self.assertNotIn("test_proposal", self.send(message, **extra))
        with self.assertRaises(Conflict):
            self.send(resources=[*self.refs, self.refs[0]])
        self.send()
        with self.f.ws.transaction(write=True) as db:
            db.execute("UPDATE designs SET revision=2 WHERE id='second'")
        with self.assertRaises(Conflict):
            self.launch()
        with self.assertRaises(Conflict):
            self.launch([self.pins[0], self.pins[1] | dict(design_revision=2)])
        with self.assertRaises(Conflict):
            self.send()
        self.assertFalse(self.f.service.run_next())

    def test_incomplete_or_substituted_authorization_rolls_back_all_children(self):
        self.send()
        single = cycle_store.Delegate(**self.target, chat=self.link, **self.pins[0])
        with self.assertRaises(Conflict):
            self.f.service.dispatch(self.f.pid, single, new_id())
        other = dict(design_id="third", design_revision=1)
        for pins in ([*self.pins, other], [other, self.pins[1]]):
            with self.assertRaises(Conflict):
                self.launch(pins)
        self.send(resources=self.refs[:1])
        with self.assertRaises(Conflict):
            self.launch()
        with self.f.ws.transaction() as db:
            self.assertEqual(cycle_store.summaries(db, self.f.pid), [])
            self.assertEqual(cycle_batches.summaries(db, self.f.pid), [])

    def test_independent_progress_published_only_to_original_turn(self):
        self.send()
        key = new_id()
        reordered = [self.pins[1] | dict(priority="high"), self.pins[0]]
        identifier = self.launch(reordered, key)
        self.assertEqual(self.launch(reordered, key), identifier)
        with self.assertRaises(Conflict):
            self.launch()
        self.assertIn("进行中", self.ask("批量测试进度怎么样了？")["content"])

        def block(phase, user, data):
            if phase == "analysis" and "待确认" in user["requirement"]:
                data.update(questions=["请明确返回字段。"])
        self.f.hook = block
        self.assertTrue(self.f.service.run_next())
        self.assertIn("受阻 1", self.ask("测试进度如何？")["content"])
        self.assertTrue(self.f.service.run_next())
        self.assertFalse(self.f.service.run_next())
        reply = self.ask("批量测试结果如何？")
        self.assertIn("已出报告 1/2", reply["content"])
        self.assertIn("用例通过 1/1", reply["content"])
        self.assertNotIn("test_proposal", reply)
        detail = self.detail()
        proposal = detail["messages"][1]["test_proposal"]
        self.assertEqual(proposal["batch_id"], identifier)
        self.assertEqual(proposal["summary"], reply["content"])
        self.assertNotIn("127.0.0.1", str(detail))
        self.assertNotIn("temporary-key", str(detail))
        updates = [e for e in detail["events"] if e["kind"] == "test.progress"]
        self.assertEqual({e["turn_id"] for e in updates}, {self.link["turn_id"]})
        with self.f.ws.transaction() as db:
            self.assertEqual(agent_store.summaries(db, self.f.pid)[0]["test_status"], "blocked")
            events = node_store.events(db, self.link["task_id"])
            self.assertEqual(events[-1]["kind"], "activity.blocked")
        self.f.visit.assert_called_once()

    def test_stale_prerequisite_updates_chat_without_a_subsequent_child_write(self):
        self.send()
        self.launch([self.pins[0], self.pins[1] | dict(depends_on=["req"])])
        self.assertTrue(self.f.service.run_next())
        self.assertIn("已出报告 1/2", self.ask("测试进度如何？")["content"])
        with self.f.ws.transaction(write=True) as db:
            db.execute("UPDATE designs SET revision=revision+1 WHERE id='req'")
        self.assertFalse(self.f.service.run_next())
        with self.f.ws.transaction() as db:
            self.assertEqual(agent_store.summaries(db, self.f.pid)[0]["test_status"], "blocked")
        proposal = self.detail()["messages"][1]["test_proposal"]
        self.assertEqual(proposal["status"], "blocked")
        self.assertIn("测试依据已变更", proposal["summary"])
        self.assertIn("已出报告 0/2，受阻 2", proposal["summary"])
        self.assertNotIn("进行中", proposal["summary"])
        self.assertEqual(self.ask("批量测试进度如何？")["content"], proposal["summary"])
        self.f.visit.assert_called_once()

    def test_mixed_builds_explain_attention_without_disclosing_build_names(self):
        with self.f.ws.transaction(write=True) as db:
            db.execute("UPDATE designs SET requirement=? WHERE id='second'", (fixture.SOURCE,))
        self.send()
        identifier = self.launch()
        self.assertTrue(self.f.service.run_next())
        self.assertTrue(self.f.service.run_next())
        with self.f.ws.transaction() as db:
            first, second = cycle_batches.status(db, self.f.pid, identifier)["items"]
        self.f.id = first["cycle_id"]
        self.f.action("regress", build="private-build")
        self.f.run_once("awaiting_signoff")
        proposal = self.detail()["messages"][1]["test_proposal"]
        self.assertEqual(proposal["status"], "blocked")
        self.assertIn("已出报告 2/2，受阻 0", proposal["summary"])
        self.assertIn("构建标识不同", proposal["summary"])
        self.assertNotIn("private-build", str(self.detail()))
        self.assertEqual(self.ask("测试结果如何？")["content"], proposal["summary"])
        with self.f.ws.transaction() as db:
            self.assertEqual(node_store.events(db, self.link["task_id"])[-1]["kind"], "activity.blocked")
        self.f.id = second["cycle_id"]
        self.f.action("regress", build="private-build")
        self.f.run_once("awaiting_signoff")
        updated = self.ask("测试结果如何？")["content"]
        self.assertIn("待人工签署", updated)
        self.assertNotIn("构建标识不同", updated)

    def test_document_import_is_atomic_idempotent_and_pins_independent_drafts(self):
        home = self.f.ws.path.parent
        for directory in ("fonts", "assets"):
            (home / directory).mkdir()
        (home / "personal.html").write_text("__PERSONAL_SESSION__", encoding="utf-8")
        origin = "http://127.0.0.1:8717"
        client = TestClient(create_app(self.f.ws, home, origin), base_url=origin)
        self.addCleanup(client.close)
        client.headers["X-Personal-Session"] = client.get("/").text
        documents = []
        for i in range(2):
            result = client.post("/local/v1/files", params=dict(name=f"doc-{i}.md"),
                                 content=(fixture.SOURCE + str(i)).encode()).json()
            documents.append(dict(source_id=result["id"], requirement=result["text"]))

        def save(rows, key):
            return client.post("/local/v1/designs/batch", headers={"Idempotency-Key": key},
                               json=dict(project="配送", documents=rows))

        self.assertEqual(save([documents[0], dict(source_id="invalid", requirement="X")], new_id()).status_code, 409)
        self.assertEqual(save([documents[0], documents[0]], new_id()).status_code, 409)
        key = new_id()
        saved = save(documents, key)
        self.assertEqual(saved.status_code, 201, saved.text)
        self.assertEqual(save(documents, key).json(), saved.json())
        self.assertEqual(save(documents[::-1], key).status_code, 409)
        pins = saved.json()["requirements"]
        self.assertEqual(len(pins), 2)
        with self.f.ws.transaction() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM designs WHERE source_id IS NOT NULL").fetchone()[0], 2)
            self.assertFalse(db.execute("SELECT 1 FROM jobs").fetchone())
        refs = [dict(kind="requirement", id=p["design_id"], revision=p["design_revision"]) for p in pins]
        self.assertEqual(self.send(resources=refs)["test_proposal"]["requirements"], pins)
        self.assertFalse(self.f.service.run_next())
