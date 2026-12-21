"""Offline checks for project navigation and agent output indexing."""
import tempfile
import unittest
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from apps.api.app.personal import agent_artifacts, agent_store, project_library, workflow
from apps.api.app.personal.agent_api import router
from apps.api.app.personal.agent_service import AgentService
from apps.api.app.personal.design import Case
from apps.api.app.personal.documents import preview
from apps.api.app.personal.storage import Conflict, Workspace, encode, project_id
from apps.api.app.personal.tables import ImportCases, spreadsheet


def example(title):
    return Case(title=title, precondition="", steps=[{"action": "申请退款", "expected": "出现退款记录"}])


class ProjectLibraryTests(unittest.TestCase):
    def setUp(self):
        self.ws = Workspace(Path(self.enterContext(tempfile.TemporaryDirectory())))
        self.service = AgentService(self.ws)
        with self.ws.transaction(write=True) as db:
            self.pid = project_id(db, "订单")
            self.other = project_id(db, "其他")
            db.execute("INSERT INTO models VALUES('m','demo','https://demo.invalid/v1','demo',1,'now')")
            db.execute("INSERT INTO agent_capabilities(model_id,tools,message) VALUES('m',1,'ok')")

    def task(self, key, project="订单", message="退款需求"):
        return self.service.dispatch(key, agent_store.Start(project=project, message=message))

    def page(self, kind, **kwargs):
        with self.ws.transaction() as db:
            return project_library.page(db, self.pid, kind, **kwargs)

    def test_import_is_a_batch_not_a_requirement_or_conversation(self):
        table = preview(self.ws, "退款.csv", "编号,标题,步骤,预期\nOrd-1,退款,申请,出现退款记录".encode())
        for name in ("订单", "其他"):
            spreadsheet(self.ws, table["id"], ImportCases(project=name), "import-" + name)
        batch, = self.page("import")["items"]
        self.assertEqual(batch["count"], 1)
        self.assertFalse(self.page("requirement")["items"])
        self.assertFalse(self.page("conversation")["items"])
        case, = self.page("case", q="ord-1", visibility="pending")["items"]
        self.assertEqual((case["design_id"], case["source"]), (batch["id"], "imported"))
        self.ws.edit_case(batch["id"], case["id"], 1, example("已复核退款"), True)
        self.ws.edit_case(batch["id"], case["id"], 2, example("未审核修改"), False)
        current, = self.page("case", q="退款记录", visibility="confirmed")["items"]
        self.assertEqual((current["revision"], current["title"]), (2, "已复核退款"))
        self.assertEqual(self.page("case", q="未审核修改")["total"], 0)
        self.assertEqual(self.page("case", q="precondition")["total"], 0)

    def test_generation_is_linked_without_implicitly_publishing_or_duplicating_it(self):
        task = self.task("new")
        other = self.task("other", "其他")
        self.task("chat", message="你好")
        with self.ws.transaction(write=True) as db:
            for item in (task, other):
                agent_artifacts.put(db, item, "scopes", points=[], confirmed=True)
                agent_artifacts.put(db, item, "drafts", status="rejected", content=example("已拒绝").model_dump())
                agent_artifacts.put(db, item, "drafts", status="draft", content=example("退款").model_dump(),
                                    source="申请退款后出现退款记录", point="申请")
            agent_store.state(db, task["id"], "ready")
        scope, = self.page("requirement")["items"]
        self.assertEqual((scope["kind"], scope["id"]), ("scope", task["turn_id"]))
        draft, = self.page("case")["items"]
        self.assertEqual((draft["kind"], draft["task_id"]), ("draft", task["id"]))
        self.assertEqual(self.page("case", visibility="confirmed")["total"], 0)
        self.assertEqual(len(self.ws.overview()["designs"]), 0)
        self.service.dispatch("accept", agent_artifacts.Decision(
            action="confirm", target=draft["id"], revision=draft["revision"]), task["id"])
        design, = self.page("requirement")["items"]
        case, = self.page("case")["items"]
        self.assertEqual((design["kind"], design["task_id"]), ("requirement", task["id"]))
        self.assertEqual((case["status"], case["design_id"], case["task_id"]),
                         ("confirmed", design["id"], task["id"]))
        self.assertEqual(self.page("case", visibility="pending")["total"], 0)
        with self.ws.transaction() as db:
            self.assertIsNone(project_library.pending_scope(db, self.pid, task["turn_id"]))

    def test_multiple_turns_share_one_requirement(self):
        first = self.task("scope")
        with self.ws.transaction(write=True) as db:
            agent_artifacts.put(db, first, "questions", text="订单关闭后？", answer="不可退款")
            agent_artifacts.start_work(db, first["id"], "later", {
                "origin_turn": first["turn_id"], "requirement": "退款需求", "answer": "不可退款"})
            agent_artifacts.put(db, dict(first, turn_id="later"), "scopes", points=[], confirmed=False)
        self.assertEqual([x["id"] for x in self.page("requirement")["items"]], ["later"])
        with self.ws.transaction() as db:
            self.assertEqual(project_library.pending_scope(db, self.pid, "later")["task_id"], first["id"])
            self.assertIsNone(project_library.pending_scope(db, self.other, "later"))
            self.assertIsNone(project_library.pending_scope(db, self.pid, first["turn_id"]))

    def test_published_cases_keep_real_owner_but_do_not_duplicate_an_unchanged_requirement(self):
        with self.ws.transaction(write=True) as db:
            original = workflow.submit(db, None, workflow.Start(project="订单", requirement="允许退款"))["id"]

        def generate(key, **changes):
            task = self.service.dispatch(key, agent_store.Start(
                project="订单", message="生成用例", design_id=original))
            with self.ws.transaction(write=True) as db:
                inputs, _ = agent_artifacts.work(db, task["id"], task["turn_id"])
                inputs.update(changes)
                db.execute("UPDATE agent_work SET inputs=? WHERE turn_id=?", (encode(inputs), task["turn_id"]))
                agent_artifacts.put(db, task, "drafts", status="draft", content=example("退款").model_dump(),
                                    source="允许退款", point="申请")
                agent_store.state(db, task["id"], "ready")
            self.assertEqual(self.page("scope")["total"], int(bool(changes)))
            draft, = self.page("draft")["items"]
            self.service.dispatch("accept-" + key, agent_artifacts.Decision(
                action="confirm", target=draft["id"], revision=draft["revision"]), task["id"])
            return task["id"]

        tid = generate("same")
        requirement, = self.page("requirement")["items"]
        self.assertEqual((requirement["id"], requirement["source"]), (original, "design"))
        case, = self.page("case")["items"]
        self.assertEqual(case["task_id"], tid)
        self.assertNotEqual(case["design_id"], original)
        self.assertEqual(self.ws.detail(case["design_id"])["points"][0]["cases"][0]["id"], case["id"])
        clarified = generate("answer", question="多久可退？", answer="7 天内")
        rule = generate("rule", clarifications=[{"questions": [], "answer": "需凭证"}])
        extended = generate("extra", requirement="允许退款，保留记录")
        rows = self.page("requirement")["items"]
        self.assertEqual({r.get("task_id") for r in rows}, {None, clarified, rule, extended})
        self.assertEqual(len(rows), 4)
        with self.ws.transaction(write=True) as db:
            turn = db.execute("SELECT turn_id FROM agent_tasks WHERE id=?", (tid,)).fetchone()[0]
            inputs, _ = agent_artifacts.work(db, tid, turn)
            inputs.update(question="校验材料？", answer="订单号")
            agent_artifacts.start_work(db, tid, "followup", inputs)
            agent_artifacts.put(db, {"id": tid, "turn_id": "followup"}, "scopes", points=[], confirmed=False)
        scope, = self.page("scope")["items"]
        self.assertEqual(scope["id"], "followup")

    def test_standalone_requirement_draft_tracks_its_task_and_revoked_code(self):
        task = self.task("write")
        foreign = self.task("foreign", "其他")
        with self.ws.transaction(write=True) as db:
            command = workflow.Start(project="订单", requirement="生成退款需求")
            generated = workflow.submit(db, None, command)["id"]
            manual = workflow.submit(db, None, command)["id"]
            for item, did in ((task, generated), (foreign, manual)):
                db.execute("UPDATE agent_work SET progress=? WHERE turn_id=?",
                           (encode({"requirement_id": did}), item["turn_id"]))
            db.execute("""INSERT INTO code_roots(id,project_id,path,identity,exclusions)
                          VALUES('main',?,'/private/orders','test','')""", (self.pid,))
            db.execute("INSERT INTO agent_sources VALUES(?,'main')", (task["id"],))
        rows = {r["id"]: r for r in self.page("requirement")["items"]}
        self.assertEqual((rows[generated]["task_id"], rows[generated]["source"]), (task["id"], "agent"))
        self.assertNotIn("task_id", rows[manual])
        with self.ws.transaction(write=True) as db:
            self.assertEqual(project_library.page(db, self.other, "requirement")["total"], 0)
            db.execute("UPDATE code_roots SET active=0 WHERE id='main'")
        self.assertEqual([r["id"] for r in self.page("requirement")["items"]], [manual])

    def test_code_and_report_follow_authorization_and_keep_the_origin_link(self):
        task = self.task("analyze")
        reused = self.task("reuse")
        with self.ws.transaction(write=True) as db:
            for root, project in (("main", self.pid), ("foreign", self.other)):
                db.execute("""INSERT INTO code_roots(id,project_id,path,identity,exclusions,current_id)
                              VALUES(?,?,'/private/order-service','test','',?)""", (root, project, root))
                db.execute("""INSERT INTO code_snapshots(id,root_id,signature,manifest,summary)
                              VALUES(?,?,'test','{}','{"files":4}')""", (root, root))
                db.execute("""INSERT INTO code_reports(id,root_id,args,fingerprint,state,body)
                              VALUES(?,?,'{"mode":"branch"}','test','done','{}')""", (root, root))
            for item in (task, reused):
                agent_artifacts.put(db, item, "reports", root_id="main", report_id="main")
                db.execute("INSERT INTO agent_sources VALUES(?,'main')", (item["id"],))
            agent_artifacts.put(db, task, "drafts", status="draft", content=example("退款").model_dump())
        self.assertEqual(self.page("scope")["total"], 1)
        self.assertEqual(self.page("draft")["total"], 1)
        root, = self.page("code")["items"]
        self.assertEqual((root["id"], root["title"]), ("main", "order-service"))
        report, = self.page("report", q="分支比较")["items"]
        self.assertNotIn("private", encode(report))
        self.assertEqual((report["id"], report["task_id"]), ("main", task["id"]))
        with self.ws.transaction(write=True) as db:
            db.execute("UPDATE code_roots SET active=0 WHERE id='main'")
        for kind in ("report", "code", "conversation", "scope", "draft"):
            self.assertEqual(self.page(kind)["total"], 0)

    def test_resource_endpoint_scopes_search_and_paging(self):
        self.task("old", message="第一条")
        second = self.task("new", message="第二条")
        self.task("other", "其他", "不应出现")
        app = FastAPI()
        app.include_router(router(self.service))
        url = f"/local/v1/projects/{self.pid}/resources"
        with TestClient(app) as client:
            page = client.get(url, params={"kind": "conversation", "limit": 1}).json()
            self.assertEqual((page["total"], page["items"][0]["id"]), (2, second["id"]))
            self.assertEqual(client.get(url, params={"kind": "conversation", "offset": 2}).json(),
                             {"items": [], "total": 2})
            for params in ({"kind": "bogus"}, {"kind": "case", "limit": 101},
                           {"kind": "case", "offset": -1}, {"kind": "case", "filter": "bogus"}):
                self.assertEqual(client.get(url, params=params).status_code, 422)
            self.assertEqual(client.get(url, params={"kind": "conversation", "q": "%"}).json()["total"], 0)
        with self.ws.transaction() as db, self.assertRaises(Conflict):
            project_library.page(db, "missing", "case")
