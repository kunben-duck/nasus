"""Offline checks for explicit references, model inputs and revocable project boundaries."""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pydantic import ValidationError

from apps.api.app.personal import agent_artifacts as items, agent_store as store, code_index, code_tree, provider
from apps.api.app.personal.agent_budget import check_current
from apps.api.app.personal.agent_delivery import Delivery
from apps.api.app.personal.agent_service import AgentService
from apps.api.app.personal.agent_signals import AgentPause
from apps.api.app.personal.design import Case
from apps.api.app.personal.storage import Conflict, Workspace, encode, insert_case, project_id

RULE = "标题保存后新地址打开文章"
CASE = Case(title="历史回读", precondition="存在文章", steps=[{"action": "访问地址", "expected": "展示原文"}])


class ContextTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.ws = Workspace(self.home / "workspace")
        self.service = AgentService(self.ws)
        with self.ws.transaction(write=True) as db:
            self.pid = project_id(db, "文章")
            db.execute("INSERT INTO models VALUES('m','fixture','https://example.invalid/v1','offline',1,'now')")
            db.execute("INSERT INTO agent_capabilities(model_id,tools,message) VALUES('m',1,'ok')")
            db.execute("INSERT INTO designs(id,project_id,status,requirement) VALUES('design',?,'confirmed',?)",
                       (self.pid, RULE))
            db.execute("INSERT INTO points(id,design_id,title,criteria) VALUES('point','design','回读','[]')")
            self.case_id = insert_case(db, "point", CASE, number="A-10")
            db.execute("UPDATE revisions SET confirmed=1")
            db.execute("INSERT INTO revisions(case_id,revision,content,confirmed) VALUES(?,2,?,0)",
                       (self.case_id, CASE.model_copy(update={"title": "未批准修改"}).model_dump_json()))
        self.origin = self.service.dispatch("origin", store.Start(project="文章", message="分享需求"))
        tid, turn = self.origin["id"], self.origin["turn_id"]
        with self.ws.transaction(write=True) as db:
            store.state(db, tid, "ready")
            db.execute("""INSERT INTO agent_messages(id,task_id,turn_id,role,content)
                       VALUES('reply',?,?,'assistant','之前讨论过短链接')""", (tid, turn))
            items.put(db, self.origin, "scopes", points=[dict(title="检查分享", source="分享需求", included=True)],
                      confirmed=False)
            self.draft = items.put(db, self.origin, "drafts", point="分享", status="draft", source="分享需求",
                                   content=dict(CASE.model_dump(), title="分享草稿"))
        self.refs = [dict(kind="conversation", id=tid, revision=2), dict(kind="scope", id=turn, revision=2),
                     dict(kind="draft", id=self.draft, revision=2), dict(kind="case", id=self.case_id, revision=1),
                     dict(kind="requirement", id="design", revision=1)]

    def detail(self, task):
        with self.ws.transaction() as db:
            return store.detail(db, task["id"])

    def snapshot(self, task):
        with self.ws.transaction() as db:
            return items.work(db, task["id"], task["turn_id"])[0]

    def start(self, refs, key="new", **kwargs):
        return self.service.dispatch(key, store.Start(project="文章", message="请参考资料设计用例",
                                                     resources=refs, **kwargs))

    def test_resolves_approved_steps_and_pending_items_once_with_labels_only_in_history(self):
        task = self.start(self.refs, design_id="design")
        with self.ws.transaction(write=True) as db:
            db.execute("UPDATE agent_messages SET content='后续修改' WHERE id='reply'")
            store.state(db, self.origin["id"], "stopped")
        self.assertEqual(self.start(self.refs, design_id="design"), task)
        inputs = self.snapshot(task)
        self.assertEqual(inputs["requirement"], RULE)
        chat, scope, draft, case, design = [r["data"] for r in inputs["resources"]]
        self.assertEqual(chat["messages"][-1]["text"], "之前讨论过短链接")
        self.assertEqual(scope["points"][0]["title"], "检查分享")
        self.assertEqual(draft["content"]["title"], "分享草稿")
        self.assertEqual(case["content"], CASE.model_dump())
        self.assertTrue(case["confirmed"])
        self.assertEqual(design["requirement"], RULE)
        labels = self.detail(task)["messages"][0]["resources"]
        self.assertEqual([r["kind"] for r in labels], [r["kind"] for r in self.refs])
        self.assertTrue(all(set(r) == {"kind", "title", "id", "revision"} for r in labels))
        self.assertNotIn("短链接", encode(labels))

    def test_follow_up_uses_pre_send_revision_and_does_not_resend_attachments(self):
        tid = self.origin["id"]
        refs = self.refs[1:3]
        task = self.service.dispatch("follow", store.Message(message="一起核对", revision=2, resources=refs), tid)
        self.assertEqual(self.snapshot(task)["resources"][1]["revision"], 2)
        with self.ws.transaction(write=True) as db:
            store.state(db, tid, "ready")
        later = self.service.dispatch("again", store.Message(message="下一件事", revision=4), tid)
        self.assertNotIn("resources", self.snapshot(later))
        self.assertEqual([bool(m.get("resources")) for m in self.detail(later)["messages"]],
                         [False, False, True, False])

    def test_latest_pending_brief_retains_its_earlier_clarifications_and_scope(self):
        tid, turn = self.origin["id"], self.origin["turn_id"]
        with self.ws.transaction(write=True) as db:
            items.put(db, self.origin, "questions", text="分享后？", answer="显示短链接")
            items.start_work(db, tid, "later", {"origin_turn": turn, "requirement": "分享需求"})
            items.put(db, {"id": tid, "turn_id": "later"}, "drafts", status="draft",
                      content=CASE.model_dump(), point="短链接", source="显示短链接")
        with self.assertRaises(Conflict):
            self.start([self.refs[1]])
        task = self.start([dict(kind="scope", id="later", revision=2)])
        brief = self.snapshot(task)["resources"][0]["data"]
        self.assertEqual(brief["questions"][0]["answer"], "显示短链接")
        self.assertEqual(brief["points"][0]["title"], "检查分享")

    def test_entire_reference_budget_is_checked_before_queueing(self):
        with self.ws.transaction(write=True) as db:
            for i in range(2):
                db.execute("INSERT INTO designs(id,project_id,status,requirement) VALUES(?,?,'draft',?)",
                           (f"long{i}", self.pid, "需" * 16000))
        with self.assertRaisesRegex(Conflict, "过长"):
            self.start([dict(kind="requirement", id=f"long{i}") for i in range(2)])
        with self.ws.transaction() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM agent_tasks").fetchone()[0], 1)

    def test_stale_duplicate_cross_project_and_client_supplied_content_fail_atomically(self):
        for ref in self.refs:
            with self.subTest(kind=ref["kind"]), self.assertRaises(Conflict):
                self.service.dispatch("foreign", store.Start(project="其他", message="检查", resources=[ref]))
            with self.assertRaises(Conflict):
                self.start([dict(ref, revision=9)])
        with self.assertRaises(Conflict):
            self.start(self.refs + self.refs[:1])
        with self.assertRaises(Conflict):
            self.service.dispatch("self", store.Message(revision=2, message="检查", resources=self.refs[:1]),
                                  self.origin["id"])
        for refs in ([dict(self.refs[0], title="伪造")], [dict(self.refs[0], content="伪造")], self.refs * 2):
            with self.assertRaises(ValidationError):
                self.start(refs)
        with self.ws.transaction() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM projects").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM agent_tasks").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*) FROM agent_work").fetchone()[0], 1)

    def test_legacy_empty_command_receipt_stays_replayable(self):
        command = store.Start(project="文章", message="分享需求")
        previous = command.model_dump(exclude={"resources", "document_text"})
        digest = hashlib.sha256(encode([None, None, "Start", previous]).encode()).hexdigest()
        with self.ws.transaction() as db:
            stored = db.execute("SELECT fingerprint FROM commands WHERE id='agent:origin'").fetchone()[0]
        self.assertEqual(stored, digest)
        self.assertEqual(self.origin, self.service.dispatch("origin", command))

    def test_controller_planner_and_batch_receive_references_without_publishing_drafts(self):
        sent = []
        replies = iter([
            {"content": "", "tool_calls": [{"type": "function", "id": "design",
                          "function": {"name": "design_tests", "arguments": "{}"}}]},
            {"content": encode(dict(questions=[], reuse=[], revisions=[],
                                    points=[dict(title="新地址回读", source=RULE)]))},
            {"content": encode({"items": [{"number": 1, "cases": [{
                "title": "新地址回读", "precondition": "存在文章",
                "steps": [{"action": "访问新地址", "expected": "打开文章"}]}]}]})},
        ])

        def offline(url, key, body):
            sent.append(body["messages"][-1]["content"])
            return {"model": "offline", "choices": [{"message": dict(role="assistant", **next(replies))}],
                    "usage": {"total_tokens": 44}}

        task = self.start(self.refs, design_id="design")
        with (patch.object(provider, "read_key", return_value="offline"),
              patch("apps.api.app.personal.agent_model.post_chat", side_effect=offline),
              patch("apps.api.app.personal.agent_cases.history", return_value=[])):
            self.assertTrue(self.service.process_next())
        result = self.detail(task)
        self.assertEqual(result["status"], "ready", result["error"])
        self.assertEqual(result["delivery"]["drafts"][0]["status"], "draft")
        self.assertEqual(len(sent), 3)
        for content in sent:
            self.assertIn("之前讨论过短链接", content)
            self.assertIn("分享草稿", content)
            self.assertIn("展示原文", content)
            self.assertNotIn("未批准修改", content)
            self.assertIn("仅供参考", content)
        self.assertEqual(json.loads(sent[1])["revisable_ids"], [self.case_id])

    def code_refs(self):
        path = self.home / "private-directory"
        path.mkdir()
        (path / "private.py").write_text("def send_article():\n    pass\n")
        info = {"symbols": [["send_article", 1], ["privateKey", 2], ["not/a/name", 3]]}
        report = {"changes": [{"path": "private.py", "kind": "modified", "hunks": [
            {"new_symbols": ["publish_article", "secretValue"], "plus": "raw diff"}]}],
            "recommendations": [{"id": self.case_id, "level": "direct", "revision": 1, "path": "private.py"}]}
        with self.ws.transaction(write=True) as db:
            db.execute("""INSERT INTO code_roots(id,project_id,path,identity,exclusions,current_id)
                          VALUES('root',?,?,?,'','snapshot')""", (self.pid, str(path), code_index.identity(path)))
            db.execute("INSERT INTO code_content VALUES('d',?)", (b"raw content",))
            db.execute("INSERT INTO code_parse VALUES('d','.py',?,?)", (code_tree.PARSER, encode(info)))
            db.execute("""INSERT INTO code_snapshots(id,root_id,signature,manifest,summary)
                          VALUES('snapshot','root','sig',?,?)""",
                       (encode({"private.py": "d"}), encode({"files": 1, "path": "private.py"})))
            db.execute("""INSERT INTO code_reports(id,root_id,args,fingerprint,state,body)
                          VALUES('report','root','{}','sig','done',?)""", (encode(report),))
        return [dict(kind="code", id="root"), dict(kind="report", id="report")]

    def test_code_samples_are_bounded_and_authorization_follows_nested_conversations(self):
        refs = self.code_refs()
        for ref in refs:
            with self.assertRaises(Conflict):
                self.service.dispatch("foreign", store.Start(project="其他", message="检查", resources=[ref]))
        task = self.start(refs)
        text = encode(self.snapshot(task))
        for forbidden in ("private", "secretValue", "raw diff", "raw content", "not/a/name"):
            self.assertNotIn(forbidden, text)
        for allowed in ("send_article", "publish_article", "历史回读"):
            self.assertIn(allowed, text)
        chat = [dict(kind="conversation", id=task["id"])]
        child = self.start(chat, key="child")
        with self.ws.transaction(write=True) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM agent_sources").fetchone()[0], 2)
            db.execute("UPDATE code_roots SET active=0")
            store.state(db, child["id"], "running")
            running = db.execute("SELECT * FROM agent_tasks WHERE id=?", (child["id"],)).fetchone()
            with self.assertRaises(AgentPause):
                check_current(db, running)
        for ref in refs + chat + [dict(kind="conversation", id=child["id"])]:
            with self.assertRaises(Conflict):
                self.start([ref], key="revoked")

    def test_live_ignore_rules_apply_to_cached_symbols_without_a_repository_walk(self):
        refs = self.code_refs()
        (self.home / "private-directory" / ".gitignore").write_text("private.py\n")
        with patch.object(code_tree, "read_directory", side_effect=AssertionError("unexpected scan")):
            task = self.start(refs)
        code, report = self.snapshot(task)["resources"]
        self.assertEqual(code["data"]["sample_symbols"], [])
        self.assertEqual(report["data"]["change_samples"], [])

    def test_generated_requirement_carries_revocation_even_via_legacy_design_id(self):
        refs = self.code_refs()
        source = self.start(refs, key="source")
        with self.ws.transaction(write=True) as db:
            db.execute("INSERT INTO designs(id,project_id,status,requirement) VALUES('brief',?,'draft','初稿')",
                       (self.pid,))
            db.execute("UPDATE agent_work SET progress=? WHERE turn_id=?",
                       (encode({"requirement_id": "brief"}), source["turn_id"]))
        ref = dict(kind="requirement", id="brief", revision=1)
        linked = self.start([ref], key="explicit")
        legacy = self.start([], key="legacy", design_id="brief")
        self.assertNotIn("resources", self.snapshot(legacy))
        with self.ws.transaction(write=True) as db:
            tasks = {r[0] for r in db.execute("SELECT task_id FROM agent_sources WHERE root_id='root'")}
            self.assertEqual(tasks, {source["id"], linked["id"], legacy["id"]})
            db.execute("UPDATE code_roots SET active=0")
        for refs, extra in (([ref], {}), ([], dict(design_id="brief")), ([ref], dict(design_id="brief"))):
            with self.assertRaises(Conflict):
                self.start(refs, **extra)

    def test_explicit_comparison_wins_and_ambiguous_references_never_pick_silently(self):
        refs = self.code_refs()

        def options(key, references, **kwargs):
            selected = self.start(references, key=key, **kwargs)
            with self.ws.transaction() as db:
                task = dict(db.execute("SELECT * FROM agent_tasks WHERE id=?", (selected["id"],)).fetchone())
            return Delivery(self.ws, task, "分析", None, None, None, None, None)._comparison_options()

        self.assertEqual(options("one", refs[:1]), {"kind": "workspace", "root_id": "root"})
        self.assertEqual(options("two", refs[1:]), {"report_id": "report"})
        with self.assertRaises(Conflict):
            options("both", refs)
        chosen = options("explicit", refs, comparison={"root_id": "root", "kind": "workspace"})
        self.assertEqual(chosen["root_id"], "root")
        self.assertNotIn("report_id", chosen)
