"""Real Deep Agents graph against scripted provider HTTP responses, never a live key."""
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch


from apps.api.app.personal import agent_artifacts, agent_store as store, project_library, provider
from apps.api.app.personal.agent_artifacts import Decision
from apps.api.app.personal.agent_service import AgentService, recover
from apps.api.app.personal.storage import Conflict, Workspace

RULE = "标题保存后新地址打开文章"
POINT = {"title": "新地址回读", "source": RULE}
CASE = {"title": "新地址回读", "precondition": "存在文章", "steps": [{"action": "访问新地址", "expected": "打开文章"}]}


def outline(points=None):
    return {"questions": ["旧地址怎么办？"], "points": points or [POINT], "reuse": [], "revisions": []}


def batch():
    return {"items": [{"number": 1, "cases": [CASE]}]}


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ws = Workspace(self.home)
        self.service = AgentService(self.ws)
        with self.ws.transaction(write=True) as db:
            for role in ("controller", "generator"):
                db.execute("INSERT INTO models VALUES(?,?,'https://example.com/v1',?,?,CURRENT_TIMESTAMP)",
                           (role, role, role, int(role == "controller")))
            db.execute("INSERT INTO agent_capabilities(model_id,tools,message) VALUES('controller',1,'ok')")
            db.execute("UPDATE agent_settings SET generator='generator'")
        self.queue = []
        self.sent = []
        self.read_key = self.enterContext(patch.object(provider, "read_key", return_value="offline"))
        self.enterContext(patch("apps.api.app.personal.agent_model.post_chat", side_effect=self.serve))

    def serve(self, url, key, body):
        self.sent.append(body["model"])
        answer = self.queue.pop(0)
        if isinstance(answer, Exception):
            raise answer
        if callable(answer):
            message = answer(body)
        elif isinstance(answer, str):
            message = {"role": "assistant", "content": "", "tool_calls": [
                {"id": "id-" + str(len(self.sent)), "type": "function",
                 "function": {"name": answer, "arguments": "{}"}}]}
        else:
            message = {"role": "assistant", "content": json.dumps(answer, ensure_ascii=False)}
        return {"model": body["model"], "choices": [{"message": message}], "usage": {"total_tokens": 44}}

    def submit(self, **extra):
        cmd = store.Start(project="文章", message=RULE, intent="design", **extra)
        self.tid = self.service.dispatch("new-task", cmd)["id"]
        self.assertTrue(self.service.process_next())
        return self.detail()

    def detail(self):
        with self.ws.transaction() as db:
            return store.detail(db, self.tid)

    def test_standalone_requirement_draft_is_linked_and_can_seed_design(self):
        def write_draft(body):
            self.assertIn("draft_requirement", [t["function"]["name"] for t in body["tools"]])
            return {"role": "assistant", "content": "", "tool_calls": [{
                "id": "doc", "type": "function", "function": {"name": "draft_requirement",
                "arguments": json.dumps({"content": RULE})}}]}

        cmd = store.Start(project="文章", message="请单独整理一份标题保存需求", mode="staged")
        task = self.service.dispatch("draft-requirement", cmd)
        self.tid = task["id"]
        self.queue = [write_draft]
        self.assertTrue(self.service.process_next())
        result = self.detail()
        self.assertEqual(result["status"], "ready", result["error"])
        self.assertEqual(self.sent, ["controller"])
        identifier = result["messages"][-1]["requirement_id"]
        self.assertEqual(task, self.service.dispatch("draft-requirement", cmd))
        self.assertEqual(len(self.ws.overview()["designs"]), 1)
        self.assertEqual(self.ws.detail(identifier)["requirement"], RULE)
        with self.ws.transaction() as db:
            item, = project_library.page(db, result["project_id"], "requirement")["items"]
        self.assertEqual((item["id"], item["status"], item["task_id"]), (identifier, "draft", self.tid))
        self.assertEqual(result["delivery"]["drafts"], [])

        def design(body):
            return {"role": "assistant", "content": "", "tool_calls": [{
                "id": "cases", "type": "function", "function": {"name": "design_tests",
                "arguments": json.dumps({"requirement_turn": task["turn_id"]})}}]}

        self.queue = [design, outline()]
        self.service.dispatch("design-from-draft", store.Message(revision=result["revision"],
                              message="按刚才的需求草稿设计测试范围"), self.tid)
        self.assertTrue(self.service.process_next())
        result = self.detail()
        self.assertEqual(result["status"], "ready", result["error"])
        self.assertEqual(result["delivery"]["scopes"][0]["points"][0]["source"], RULE)

    def test_resume_by_reference_after_side_question_and_worker_restart(self):
        plain = lambda body: {"role": "assistant", "content": "仅回答问题"}
        first = self.service.dispatch("remember", store.Start(project="书签", message=RULE, mode="staged"))
        self.tid = first["id"]
        self.queue = [plain, plain]
        self.assertTrue(self.service.process_next())
        self.service.dispatch("side-question", store.Message(revision=self.detail()["revision"],
                              message="你能做什么？"), self.tid)
        self.assertTrue(self.service.process_next())
        self.assertEqual(self.detail()["delivery"]["scopes"], [])
        self.service = AgentService(Workspace(self.home))

        def resume(body):
            self.assertNotIn("tool_choice", body)
            self.assertIn(first["turn_id"], body["messages"][-1]["content"])
            args = json.dumps({"requirement_turn": first["turn_id"]})
            return {"role": "assistant", "content": "", "tool_calls": [{"id": "resume",
                    "type": "function", "function": {"name": "design_tests", "arguments": args}}]}

        self.queue = [resume, outline()]
        self.service.dispatch("resume-design", store.Message(revision=self.detail()["revision"],
                              message="继续，按之前的需求设计范围"), self.tid)
        self.assertTrue(self.service.process_next())
        result = self.detail()
        self.assertEqual(result["status"], "ready", result["error"])
        self.assertEqual(result["delivery"]["scopes"][0]["points"][0]["source"], RULE)
        self.assertFalse(result["delivery"]["scopes"][0]["confirmed"])

    def test_long_conversation_recalls_an_older_rule_without_replaying_every_turn(self):
        old = "远期规则：导出时保留表头"
        cmd = store.Start(project="归档", message=old, max_calls=20, max_tokens=400000)
        self.tid = self.service.dispatch("first", cmd)["id"]
        self.queue = [lambda body: {"role": "assistant", "content":"已收到"}] * 10
        self.assertTrue(self.service.process_next())
        for i in range(9):
            self.service.dispatch("turn-" + str(i), store.Message(revision=self.detail()["revision"],
                                  message=f"普通插问 {i}"), self.tid)
            self.assertTrue(self.service.process_next())
        def recall(body):
            humans = [m for m in body["messages"] if m["role"] == "user"]
            self.assertEqual(len(humans), 8)
            self.assertFalse(any(m["content"] == old for m in humans))
            return {"role": "assistant", "content": "", "tool_calls": [{"id":"lookup", "type":"function",
                    "function":{"name":"recall_task", "arguments":json.dumps({"query":"导出"})}}]}
        def check_result(body):
            self.assertIn(old, body["messages"][-1]["content"])
            return {"role":"assistant", "content":old}
        self.queue = [recall, check_result]
        self.service.dispatch("lookup", store.Message(revision=self.detail()["revision"],
                              message="导出有什么规则？"), self.tid)
        self.assertTrue(self.service.process_next())
        self.assertEqual(self.detail()["messages"][-1]["content"], old)
        self.assertFalse(self.detail()["delivery"]["drafts"])

    def test_foreign_requirement_turn_cannot_seed_generation(self):
        first = self.service.dispatch("foreign", store.Start(project="甲", message="private rule"))
        self.service.dispatch("stop", store.Action(revision=1, action="stop"), first["id"])
        def cross_task(body):
            self.assertNotIn("private rule", str(body["messages"]))
            return {"role": "assistant", "content": "", "tool_calls": [{"id":"ref", "type":"function",
                    "function":{"name":"design_tests","arguments":json.dumps({"requirement_turn":first["turn_id"]})}}]}
        self.queue = [cross_task]
        self.tid = self.service.dispatch("other", store.Start(project="乙", message="继续原任务"))["id"]
        self.assertTrue(self.service.process_next())
        self.assertEqual(self.detail()["status"], "failed")
        self.assertFalse(self.detail()["delivery"]["scopes"])
        self.assertEqual(self.sent, ["controller"])

    def test_saved_model_reused_for_probe_controller_and_generation(self):
        config = provider.Connection(name="saved", model="shared", url="https://example.com/v1",
                                     api_key="saved-placeholder")
        with patch.object(provider, "test_connection") as test, patch.object(provider, "save_key") as save:
            mid = self.ws.add_model(config)
            test.assert_called_once_with(config, "saved-placeholder")
            save.assert_called_once_with(mid, "saved-placeholder")
        with patch("apps.api.app.personal.agent_model.probe", return_value={"tools": True, "message": "ok"}) as probe:
            self.service.probe(mid)
            self.assertEqual(probe.call_args.args[1], "saved-placeholder")
        self.ws.activate(mid)
        with self.ws.transaction(write=True) as db:
            # A separate analyst should not unlock unless a task is delegated.
            db.execute("UPDATE agent_settings SET generator=NULL, analyst='controller'")
        self.queue = ["design_tests", outline(), batch()] * 2
        result = self.submit()
        self.assertEqual(result["status"], "ready", result["error"])
        self.assertNotIn("credentials", [event["kind"] for event in result["events"]])
        self.service.dispatch("second-task", store.Start(project="文章", message=RULE, intent="design"))
        self.assertTrue(self.service.process_next())
        self.assertEqual(self.sent, ["shared"] * 6)
        self.read_key.assert_not_called()
        self.assertNotIn("saved-placeholder", json.dumps(result))
        self.assertNotIn("saved-placeholder", json.dumps(self.ws.overview()))
        for path in self.home.glob("*.sqlite3*"):
            self.assertNotIn(b"saved-placeholder", path.read_bytes())

    def test_existing_model_unlocked_once_across_roles_and_tasks(self):
        with self.ws.transaction(write=True) as db:
            db.execute("UPDATE agent_settings SET generator=NULL")
        self.queue = ["design_tests", outline(), batch()] * 2
        self.assertEqual(self.submit()["status"], "ready")
        self.service.dispatch("again", store.Start(project="文章", message=RULE, intent="design"))
        self.assertTrue(self.service.process_next())
        self.assertEqual(len(self.sent), 6)
        self.read_key.assert_called_once_with("controller")

    def test_generation_continues_past_both_legacy_quotas(self):
        self.queue = ["design_tests", outline(), batch()]
        result = self.submit(max_calls=1, max_tokens=1)
        self.assertEqual(result["status"], "ready", result["error"])
        self.assertEqual(len(result["delivery"]["questions"]), 1)
        self.assertEqual(result["budget"]["used_tokens"], 132)
        self.assertEqual(self.sent, ["controller", "generator", "generator"])
        self.assertEqual(len(result["delivery"]["drafts"]), 1)
        self.assertEqual(result["budget"]["used_calls"], 3)
        self.assertIn("旧地址怎么办", result["messages"][-1]["content"])

    def test_pending_scope_and_task_only_draft_have_no_project_side_effects(self):
        self.queue = ["design_tests", outline(), "design_tests", batch()]
        result = self.submit(mode="staged")
        self.assertEqual(result["status"], "ready", result["error"])
        scope = result["delivery"]["scopes"][0]
        first_turn = result["messages"][0]["turn_id"]
        self.assertEqual(scope["turn_id"], first_turn)
        self.assertEqual(result["delivery"]["questions"][0]["turn_id"], first_turn)
        self.assertEqual(result["delivery"]["coverage"][0]["state"], "scope")
        self.assertFalse(scope["confirmed"])
        self.assertFalse(result["delivery"]["drafts"])
        forged = Decision(revision=result["revision"], target=scope["id"], action="scope",
                          points=[dict(POINT, included=True, source="其他预期")])
        with self.assertRaises(Conflict):
            self.service.dispatch("invalid-scope", forged, self.tid)
        valid = Decision(revision=result["revision"], target=scope["id"], action="scope", points=scope["points"])
        receipt = self.service.dispatch("choose-scope", valid, self.tid)
        self.assertTrue(self.service.process_next())
        self.assertEqual(self.service.dispatch("choose-scope", valid, self.tid), receipt)
        self.assertFalse(self.service.process_next())
        ready = self.detail()
        self.assertEqual(ready["delivery"]["coverage"][0]["state"], "draft")
        self.assertIn("旧地址怎么办", ready["messages"][-1]["content"])
        draft = ready["delivery"]["drafts"][0]
        self.assertNotEqual(first_turn, receipt["turn_id"])
        self.assertEqual([m["turn_id"] for m in ready["messages"]], [first_turn] * 2 + [receipt["turn_id"]] * 2)
        self.assertEqual(ready["delivery"]["scopes"][0]["turn_id"], first_turn)
        self.assertEqual(draft["turn_id"], receipt["turn_id"])
        self.assertFalse(self.ws.overview()["designs"])
        confirm = Decision(revision=ready["revision"], action="confirm", target=draft["id"])
        received = self.service.dispatch("confirm-case", confirm, self.tid)
        self.assertEqual(received, self.service.dispatch("confirm-case", confirm, self.tid))
        saved = self.ws.detail(self.detail()["delivery"]["drafts"][0]["design_id"])
        self.assertTrue(saved["points"][0]["cases"][0]["versions"][0]["confirmed"])
        self.assertEqual(len(self.ws.overview()["designs"]), 1)
        self.assertEqual(self.detail()["delivery"]["coverage"][0]["state"], "confirmed")
        current = self.detail()["delivery"]["drafts"][0]
        self.assertEqual(current["turn_id"], receipt["turn_id"])
        from apps.api.app.personal.design import Case
        self.ws.edit_case(current["design_id"], current["case_id"], 1,
                          Case.model_validate(dict(CASE, title="改版后回读")), True)
        self.assertEqual(self.detail()["delivery"]["coverage"][0]["state"], "review")

    def test_follow_up_keeps_previous_outputs_on_their_own_turn_even_without_a_reply(self):
        first = self.service.dispatch("first", store.Start(project="文章", message="分析回归范围"))
        self.tid = first["id"]
        with self.ws.transaction(write=True) as db:
            project = db.execute("SELECT project_id FROM agent_tasks WHERE id=?", (self.tid,)).fetchone()[0]
            db.execute("""INSERT INTO code_roots(id,project_id,path,identity,exclusions)
                          VALUES('root',?,'/example','test','')""", (project,))
            agent_artifacts.put(db, first, "reports", report_id="report", root_id="root",
                                summary="历史报告", recommendations=[], selected=[], files=[])
            agent_artifacts.put(db, first, "reuse", case_id="case", title="旧用例", reason="行为相同", revision=1)
            agent_artifacts.put(db, first, "warning", text="请核对基线", intent="analyze")
        self.service.dispatch("stop", store.Action(revision=self.detail()["revision"], action="stop"), self.tid)
        second = self.service.dispatch("follow", store.Message(revision=self.detail()["revision"],
                                       message="请解释一下回归范围"), self.tid)
        self.queue = [lambda body: {"role": "assistant", "content": "这是一次普通追问。"}]
        self.assertTrue(self.service.process_next())
        result = self.detail()
        self.assertEqual([m["turn_id"] for m in result["messages"]], [first["turn_id"], second["turn_id"],
                                                                      second["turn_id"]])
        delivery = result["delivery"]
        self.assertEqual(delivery["reports"][0]["turn_id"], first["turn_id"])
        self.assertEqual(delivery["reuse"][0]["turn_id"], first["turn_id"])
        self.assertEqual(delivery["change_warning"], "请核对基线")
        self.assertEqual(delivery["change_warning_turn_id"], first["turn_id"])

    def test_model_omission_does_not_shrink_the_source_checklist(self):
        self.queue = ["design_tests", outline(), batch()]
        cmd = store.Start(project="文章", message=RULE + "。刷新后标签不变。旧地址是否保留尚未明确。", intent="design")
        self.tid = self.service.dispatch("missing", cmd)["id"]
        self.assertTrue(self.service.process_next())
        rows = self.detail()["delivery"]["coverage"]
        self.assertEqual([r["state"] for r in rows], ["draft", "missing", "question"])
        self.assertEqual(rows[1]["rule"], "刷新后标签不变")

    def test_shared_outcome_does_not_cover_two_different_actors(self):
        self.queue = ["design_tests", outline([dict(POINT, source="打开文章")]), batch()]
        cmd = store.Start(project="文章", message="作者可以打开文章。访客可以打开文章。", intent="design")
        self.tid = self.service.dispatch("ambiguous", cmd)["id"]
        self.assertTrue(self.service.process_next())
        result = self.detail()["delivery"]
        self.assertEqual(len(result["drafts"]), 1)
        self.assertEqual([r["state"] for r in result["coverage"]], ["missing", "missing"])

    def test_reject_generic_edits_without_approving_or_publishing(self):
        self.queue = ["design_tests", outline(), batch()]
        ready = self.submit()
        did = ready["delivery"]["drafts"][0]["id"]
        generic = {**CASE, "steps": [{"action": "打开新地址", "expected": "符合预期"}]}
        self.service.dispatch("edit", Decision(revision=ready["revision"], action="edit", target=did,
                                                content=generic), self.tid)
        edited = self.detail()
        self.assertEqual(edited["delivery"]["coverage"][0]["state"], "review")
        with self.assertRaisesRegex(Conflict, "可观察"):
            self.service.dispatch("confirm", Decision(revision=edited["revision"], action="confirm",
                                                       target=did), self.tid)
        self.assertEqual(self.ws.overview()["designs"], [])

    def test_unknown_generation_is_not_automatically_retried(self):
        self.queue = ["design_tests", outline(), provider.ModelError("unknown", unknown=True)]
        result = self.submit()
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["budget"]["reserved_calls"], 1)
        with self.ws.transaction(write=True) as db:
            recover(db)
        self.assertFalse(self.service.process_next())
        self.assertEqual(len(self.sent), 3)
        self.assertEqual(self.detail()["delivery"]["drafts"], [])

    def test_staged_revision_only_after_selection_and_never_self_approved(self):
        self.queue = ["design_tests", outline(), batch()]
        first = self.submit()
        original = first["delivery"]["drafts"][0]
        self.service.dispatch("accept-old", Decision(action="confirm", revision=first["revision"],
                                                      target=original["id"]), self.tid)
        saved = self.detail()["delivery"]["drafts"][0]
        updated = {**CASE, "steps": [{"action": "访问新地址", "expected": "显示新标题"}]}
        self.queue = ["design_tests", {"questions": [], "points": [], "reuse": [], "revisions": [{
            "reason": "新要求", "case_id": saved["case_id"], "source": "显示新标题", "content": updated,
        }]}, "design_tests"]
        self.tid = self.service.dispatch("second-task", store.Start(project="文章", message="新地址回读显示新标题",
                                           mode="staged", intent="design"))["id"]
        self.assertTrue(self.service.process_next())
        ready = self.detail()
        self.assertEqual(ready["delivery"]["drafts"], [])
        scope = ready["delivery"]["scopes"][0]
        self.service.dispatch("scope-revision", Decision(action="scope", revision=ready["revision"],
            target=scope["id"], points=scope["points"]), self.tid)
        self.assertTrue(self.service.process_next())
        result = self.detail()
        proposal = result["delivery"]["drafts"][0]
        self.assertEqual(proposal["original"], CASE)
        self.assertEqual(proposal["content"], updated)
        self.service.dispatch("reject-change", Decision(action="reject", revision=result["revision"],
            target=proposal["id"]), self.tid)
        self.assertEqual(len(self.ws.detail(saved["design_id"])["points"][0]["cases"][0]["versions"]), 1)

    def test_cross_task_decision_rejected_and_unchanged(self):
        self.queue = ["design_tests", outline(), batch()]
        result = self.submit()
        foreign = self.service.dispatch("other-project", store.Start(project="乙", message=RULE))["id"]
        self.service.dispatch("stop-other", store.Action(revision=1, action="stop"), foreign)
        with self.assertRaises(Conflict):
            self.service.dispatch("wrong-task", Decision(action="confirm", revision=2,
                target=result["delivery"]["drafts"][0]["id"]), foreign)
        with self.ws.transaction() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM agent_decisions").fetchone()[0], 0)
        self.assertFalse(self.ws.overview()["designs"])

    def test_existing_v4_opens_after_backup_with_same_messages(self):
        self.service.dispatch("before-v5", store.Start(project="甲", message=RULE))
        with self.ws.transaction(write=True) as db:
            for table in ("agent_items", "agent_decisions", "agent_work", "case_terms"):
                db.execute("DROP TABLE " + table)
            db.execute("PRAGMA user_version=4")
        self.ws = Workspace(self.home)
        with closing(sqlite3.connect(next(self.home.glob("before-v5-*.sqlite3")))) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 4)
            self.assertEqual(db.execute("SELECT content FROM agent_messages").fetchone()[0], RULE)
        with self.ws.transaction() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 10)
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
