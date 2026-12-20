"""Real Deep Agents graph against scripted provider HTTP responses, never a live key."""
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch


from apps.api.app.personal import agent_store as store, provider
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
        self.enterContext(patch.object(provider, "read_key", return_value="offline"))
        self.enterContext(patch("apps.api.app.personal.agent_model._prepare", side_effect=lambda url, key, body: body))
        self.enterContext(patch("apps.api.app.personal.agent_model._send", side_effect=self.serve))

    def serve(self, transport, body):
        self.sent.append(body["model"])
        answer = self.queue.pop(0)
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, str):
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

    def test_auto_budgets_and_resume_unsaved_batch(self):
        self.queue = ["design_tests", outline(), batch()]
        result = self.submit(max_calls=2)
        self.assertEqual(result["status"], "budget", result["error"])
        self.assertEqual(len(result["delivery"]["questions"]), 1)
        self.assertEqual(result["delivery"]["drafts"], [])
        self.service = AgentService(Workspace(self.home))
        with self.ws.transaction(write=True) as db:
            recover(db)
        self.assertFalse(self.service.process_next())
        action = store.Action(revision=result["revision"], action="extend", add_calls=1)
        self.service.dispatch("more-budget", action, self.tid)
        self.assertTrue(self.service.process_next())
        result = self.detail()
        self.assertEqual(result["status"], "ready", result["error"])
        self.assertEqual(self.sent, ["controller", "generator", "generator"])
        self.assertEqual(len(result["delivery"]["drafts"]), 1)
        self.assertEqual(result["budget"]["used_calls"], 3)
        self.assertIn("旧地址怎么办", result["messages"][-1]["content"])

    def test_pending_scope_and_task_only_draft_have_no_project_side_effects(self):
        self.queue = ["design_tests", outline(), "design_tests", batch()]
        result = self.submit(mode="staged")
        self.assertEqual(result["status"], "ready", result["error"])
        scope = result["delivery"]["scopes"][0]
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
        self.assertIn("旧地址怎么办", ready["messages"][-1]["content"])
        draft = ready["delivery"]["drafts"][0]
        self.assertFalse(self.ws.overview()["designs"])
        confirm = Decision(revision=ready["revision"], action="confirm", target=draft["id"])
        received = self.service.dispatch("confirm-case", confirm, self.tid)
        self.assertEqual(received, self.service.dispatch("confirm-case", confirm, self.tid))
        saved = self.ws.detail(self.detail()["delivery"]["drafts"][0]["design_id"])
        self.assertTrue(saved["points"][0]["cases"][0]["versions"][0]["confirmed"])
        self.assertEqual(len(self.ws.overview()["designs"]), 1)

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
            for table in ("agent_items", "agent_decisions", "agent_work"):
                db.execute("DROP TABLE " + table)
            db.execute("PRAGMA user_version=4")
        self.ws = Workspace(self.home)
        with closing(sqlite3.connect(next(self.home.glob("before-v5-*.sqlite3")))) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 4)
            self.assertEqual(db.execute("SELECT content FROM agent_messages").fetchone()[0], RULE)
        with self.ws.transaction() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 5)
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
