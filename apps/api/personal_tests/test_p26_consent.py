"""UI decisions, diagrams and cropped screenshots require distinct, cycle-scoped consent."""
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
                       dict(ui_vision=not cycle.get("ui_vision")), dict(ui_vision=1),
                       dict(ui_screenshot=not cycle.get("ui_screenshot")), dict(ui_screenshot=1),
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

    def test_vision_does_not_change_legacy_receipt_or_preselect_for_new_cycles(self):
        f = self.fixture(test_delegate_flow.DelegationTests)
        key = new_id()
        self.assertEqual(f.start(key, ui_agent=True), f.start(key, ui_agent=True, ui_vision=False))
        with self.assertRaises(Conflict):
            f.start(key, ui_agent=True, ui_vision=True, ui_controller_id="a")
        with f.ws.transaction() as db:
            old = store.get(db, f.pid, f.id)
            self.assertNotIn("ui_vision", old)
            self.assertNotIn("ui_vision", old["_authorization"])
            self.check_scope(old, "a")
        for fields in (dict(ui_vision=True), dict(ui_vision=True, model_planning=True),
                       dict(ui_agent=True, ui_vision="true", ui_controller_id="a"),
                       dict(ui_controller_id="a"), dict(ui_agent=True, ui_vision=True),
                       dict(ui_agent=True, ui_vision=True, ui_controller_id="")):
            with self.assertRaises(ValidationError):
                f.start(**fields)
        with self.assertRaises(ValidationError):
            store.Action(action="retry", revision=1, ui_vision=True)
        f.start(ui_agent=True, ui_vision=True, ui_controller_id="a", remember=True)
        self.assertTrue(f.read()["ui_vision"])
        with f.ws.transaction() as db:
            cycle = store.get(db, f.pid, f.id)
            self.assertTrue(cycle["_authorization"]["ui_vision"])
            self.check_scope(cycle, "a")
            self.assertNotIn("ui_vision", delegate_store.defaults(db, f.pid))
        f.start(ui_agent=True)
        self.assertNotIn("ui_vision", f.read())

    def test_screenshots_need_separate_consent_and_cannot_be_added_on_retry(self):
        f = self.fixture(test_delegate_flow.DelegationTests)
        for fields in (dict(ui_screenshot=True), dict(ui_agent=True, ui_screenshot=True),
                       dict(ui_controller_id="a", ui_screenshot=True),
                       dict(ui_agent=True, ui_controller_id="a", ui_screenshot="true"),
                       dict(ui_agent=True, ui_controller_id="a", ui_vision=True, ui_screenshot=True)):
            with self.subTest(fields=fields), self.assertRaises(ValidationError):
                f.start(**fields)
        for action in ("retry", "supplement", "regress", "grant_writes"):
            with self.assertRaises(ValidationError):
                store.Action(action=action, revision=1, ui_screenshot=True)
        for diagram in (False, True):
            key = new_id()
            original = dict(ui_agent=True, ui_controller_id="a", ui_vision=diagram)
            self.assertEqual(f.start(key, **original), f.start(key, ui_screenshot=False, **original))
            with self.assertRaises(Conflict):
                f.start(key, ui_agent=True, ui_controller_id="a", ui_screenshot=True)
            with f.ws.transaction() as db:
                old = store.get(db, f.pid, f.id)
                self.assertNotIn("ui_screenshot", old["_authorization"])
                with self.assertRaises(Conflict):
                    browser_scope.authorized(old | dict(ui_vision=False, ui_screenshot=True))

        f.start(ui_agent=True, ui_controller_id="a", ui_screenshot=True, remember=True)
        self.assertTrue(f.read()["ui_screenshot"])
        self.assertNotIn("ui_vision", f.read())
        with f.ws.transaction() as db:
            cycle = store.get(db, f.pid, f.id)
            self.assertTrue(cycle["_authorization"]["ui_screenshot"])
            self.assertNotIn("ui_screenshot", delegate_store.defaults(db, f.pid))
            self.assertFalse(store.stale(db, cycle))
            self.check_scope(cycle, "a")
            with self.assertRaises(Conflict):
                browser_scope.authorized(cycle | dict(ui_screenshot=False, ui_vision=True))
        f.start(ui_agent=True)
        self.assertNotIn("ui_screenshot", f.read())

    def test_controller_change_between_selection_and_submit_does_not_redirect_authority(self):
        f = self.fixture(test_cycle_batches.BatchTests)
        with f.ws.transaction(write=True) as db:
            db.execute("UPDATE agent_settings SET controller='g'")
        for images in ({}, dict(ui_vision=True), dict(ui_screenshot=True)):
            for submit in (f.f.start, f.start):
                with self.subTest(images=images, submit=submit), self.assertRaisesRegex(Conflict, "主控模型已变更"):
                    submit(ui_agent=True, ui_controller_id="a", **images)
        with f.ws.transaction() as db:
            for table in ("test_cycles", "cycle_batches", "cycle_receipts"):
                self.assertFalse(db.execute(f"SELECT * FROM {table}").fetchall())
        f.f.start(ui_agent=True, ui_vision=True, ui_controller_id="g")
        self.assertNotIn("ui_controller_id", f.f.read())
        with f.ws.transaction() as db:
            self.check_scope(store.get(db, f.project, f.f.id), "g")
            self.assertNotIn("ui_controller_id", delegate_store.defaults(db, f.project))

    def test_batch_vision_is_an_explicit_scope_on_all_children(self):
        f = self.fixture(test_cycle_batches.BatchTests)
        with self.assertRaises(ValidationError):
            f.command(ui_vision=True)
        for permission, label in (("ui_vision", "已授权发送脱敏示意图"), ("ui_screenshot", "核验新会话时发送裁剪截图")):
            children = f.start(ui_agent=True, ui_controller_id="a", **{permission: True})
            self.assertTrue(f.detail()[permission])
            self.assertIn(label, f.detail()["markdown"])
            for item in children:
                cycle = f.child(item)
                self.check_scope(cycle, "a")
                self.assertTrue(cycle["_authorization"][permission])

    def test_chat_requires_explicit_permission_at_launch(self):
        chat = self.fixture(test_chat_cycle.ChatCycleTests)
        self.assertNotIn("ui_agent", chat.original()["test_proposal"])
        self.assertNotIn("ui_vision", chat.original()["test_proposal"])
        identifier = chat.launch(ui_agent=True, ui_vision=True, ui_controller_id="a")
        with chat.f.ws.transaction() as db:
            cycle = store.get(db, chat.f.pid, identifier)
            self.assertTrue(cycle["ui_vision"])
            self.check_scope(cycle, "a")

    def test_chat_only_sends_screenshots_after_explicit_launch_grant(self):
        chat = self.fixture(test_chat_cycle.ChatCycleTests)
        self.assertNotIn("ui_screenshot", chat.original()["test_proposal"])
        identifier = chat.launch(ui_agent=True, ui_screenshot=True, ui_controller_id="a")
        with chat.f.ws.transaction() as db:
            cycle = store.get(db, chat.f.pid, identifier)
            self.assertTrue(cycle["_authorization"]["ui_screenshot"])
            self.assertNotIn("ui_vision", cycle)
            self.check_scope(cycle, "a")

    def test_batch_binds_each_child_individually(self):
        f = self.fixture(test_cycle_batches.BatchTests)
        first, second = [f.child(item) for item in f.start(ui_agent=True)]
        self.check_scope(first, "a")
        self.check_scope(second, "a")
        self.assertTrue(f.detail()["ui_agent"])
        self.assertNotIn("ui_vision", f.detail())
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
            self.assertNotIn("ui_vision", cycle["_ui_authorization"])
            with self.assertRaises(ValidationError):
                store.AutoStart.model_validate(command.model_dump() | dict(ui_vision=True, ui_agent=False))
            for mode in ({}, dict(ui_vision=True), dict(ui_screenshot=True)):
                mismatch = store.AutoStart.model_validate(command.model_dump() | mode | dict(ui_controller_id="a"))
                with self.assertRaisesRegex(Conflict, "主控模型已变更"):
                    store.new(db, f.project, mismatch)
            for mode in ("ui_vision", "ui_screenshot"):
                pinned = store.AutoStart.model_validate(command.model_dump() | {mode: True, "ui_controller_id": "m"})
                images = store.new(db, f.project, pinned)
                self.assertTrue(images["_ui_authorization"][mode])
                self.check_scope(images, "m")
                store.queue(images, "retry", images["build"], "重试")
                self.check_scope(images, "m")
        self.check_scope(cycle, "m")
        store.queue(cycle, "retry", cycle["build"], "重试")
        self.check_scope(cycle, "m")
        with self.assertRaises(Conflict):
            browser_scope.authorized(cycle | dict(_ui_authorization={}))
