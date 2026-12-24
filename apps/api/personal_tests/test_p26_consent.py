"""P26 model-driven interaction requires its own durable, cycle-scoped consent."""
import unittest

from pydantic import ValidationError

from apps.api.app.personal import browser_scope, cycle_store as store, delegate_store
from apps.api.app.personal.storage import Conflict, new_id
from apps.api.personal_tests import test_chat_cycle, test_cycle_batches, test_cycle_store, test_delegate_flow


class UiAgentConsentTests(unittest.TestCase):
    def fixture(self, cls):
        f = cls()
        self.addCleanup(f.doCleanups)
        f.setUp()
        return f

    def check_scope(self, cycle, model):
        self.assertIs(cycle["ui_agent"], True)
        self.assertFalse(cycle["model_planning"])
        self.assertFalse(cycle["allow_writes"])
        self.assertEqual(cycle["_controller"], model)
        self.assertEqual(browser_scope.authorized(cycle), [])
        for change in (dict(ui_agent=False), dict(ui_agent=1), dict(_controller="other"),
                       dict(origin="https://other.example.org"), dict(allow_writes=True),
                       dict(entry_path="/other"), dict(browser_authorized=False), dict(id=new_id()),
                       dict(model_planning=True), dict(auto_regress=True)):
            with self.subTest(change=change), self.assertRaisesRegex(Conflict, "UI 执行"):
                browser_scope.authorized(cycle | change)

    def test_legacy_receipt_and_planning_consent_do_not_enable_ui_decisions(self):
        f = self.fixture(test_delegate_flow.DelegationTests)
        key = new_id()
        identifier = f.start(key, model_planning=True)
        self.assertEqual(identifier, f.start(key, model_planning=True, ui_agent=False))
        with self.assertRaises(Conflict):
            f.start(key, model_planning=True, ui_agent=True)
        with self.assertRaises(ValidationError):
            f.start(ui_agent="yes")
        with self.assertRaises(ValidationError):
            store.Action(action="retry", revision=1, ui_agent=True)
        with f.ws.transaction() as db:
            cycle = store.get(db, f.pid, identifier)
        self.assertNotIn("ui_agent", cycle)
        self.assertNotIn("ui_agent", cycle["_authorization"])
        self.assertEqual(browser_scope.authorized(cycle), [])
        with self.assertRaises(Conflict):
            browser_scope.authorized(cycle | dict(ui_agent=True))

    def test_direct_delegate_keeps_pinned_controller_but_not_permission_in_defaults(self):
        f = self.fixture(test_delegate_flow.DelegationTests)
        with f.ws.transaction(write=True) as db:
            db.execute("UPDATE agent_settings SET controller='g'")
        f.start(ui_agent=True, remember=True)
        with f.ws.transaction(write=True) as db:
            db.execute("UPDATE agent_settings SET controller='a'")
            cycle = store.get(db, f.pid, f.id)
            self.assertIn("url", delegate_store.defaults(db, f.pid))
            self.assertNotIn("ui_agent", delegate_store.defaults(db, f.pid))
            self.assertFalse(store.stale(db, cycle))
        self.check_scope(cycle, "g")
        self.assertEqual(cycle["_authorization"]["controller"], "g")
        self.assertTrue(f.read()["ui_agent"])
        self.assertNotIn("_controller", f.read())
        with self.assertRaises(Conflict):
            browser_scope.authorized(cycle | dict(_authorization={}))
        f.start()
        self.assertNotIn("ui_agent", f.read())
        with f.ws.transaction(write=True) as db:
            db.execute("INSERT INTO disabled_skills(project_id,skill_id) VALUES(?,'ui-automation')", (f.pid,))
        with self.assertRaisesRegex(Conflict, "浏览器自动化"):
            f.start(ui_agent=True)

    def test_chat_requires_explicit_permission_at_launch(self):
        chat = self.fixture(test_chat_cycle.ChatCycleTests)
        self.assertNotIn("ui_agent", chat.original()["test_proposal"])
        identifier = chat.launch(ui_agent=True)
        with chat.f.ws.transaction() as db:
            self.check_scope(store.get(db, chat.f.pid, identifier), "a")

    def test_batch_binds_each_child_individually(self):
        f = self.fixture(test_cycle_batches.BatchTests)
        first, second = [f.child(item) for item in f.start(ui_agent=True)]
        self.check_scope(first, "a")
        self.check_scope(second, "a")
        self.assertTrue(f.detail()["ui_agent"])
        self.assertIn("已授权主控模型选择 UI 操作", f.detail()["markdown"])
        with self.assertRaises(Conflict):
            browser_scope.authorized(second | dict(_authorization=first["_authorization"]))

    def test_approved_cases_require_a_model_and_keep_scope_on_retry(self):
        f = self.fixture(test_cycle_store.CycleStoreTests)
        with self.assertRaises(ValidationError):
            f.start(ui_agent=True)
        command = store.AutoStart(url="http://127.0.0.1:8200/chat", authorized=True, browser_authorized=True,
                                  cases=[dict(case_id=f.ids["base"], revision=2, design_revision=2)], ui_agent=True)
        with f.ws.transaction(write=True) as db:
            with self.assertRaisesRegex(Conflict, "主控模型"):
                store.new(db, f.project, command)
            db.execute("INSERT INTO models VALUES('m','主控','https://example.com/v1','controller',1,'now')")
            cycle = store.new(db, f.project, command)
            self.assertIsNone(cycle["_model"])
            store.save(db, cycle)
            cycle = store.get(db, f.project, cycle["id"])
            self.assertTrue(store.detail(db, f.project, cycle["id"])["ui_agent"])
            self.assertFalse(store.stale(db, cycle))
        self.check_scope(cycle, "m")
        store.queue(cycle, "retry", cycle["build"], "重试")
        self.check_scope(cycle, "m")
        with self.assertRaises(Conflict):
            browser_scope.authorized(cycle | dict(_ui_authorization={}))
