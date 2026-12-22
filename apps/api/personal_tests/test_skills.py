"""Offline discovery, project preferences, and authorized skill dispatch."""
from importlib import import_module
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from apps.api.app.personal import skill_registry as skills
from apps.api.app.personal.api import create_app
from apps.api.app.personal.design import Case
from apps.api.app.personal.storage import Conflict, Workspace, insert_case, project_id


class SkillTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ws = Workspace(self.home)
        with self.ws.transaction(write=True) as db:
            self.project = project_id(db, "订单")
            self.other = project_id(db, "发票")
            self.pinned = skills.snapshot(db, self.project)
        self.url = f"/local/v1/projects/{self.project}/skills"

    def client(self):
        origin = "http://127.0.0.1:17658"
        (self.home / "personal.html").write_text("__PERSONAL_SESSION__")
        for folder in ("fonts", "assets"):
            (self.home / folder).mkdir()
        # No lifespan or worker threads. All requests use the in-process app.
        client = TestClient(create_app(self.ws, self.home, origin), base_url=origin)
        self.addCleanup(client.close)
        self.assertEqual(client.get(self.url).status_code, 403)
        client.headers["X-Personal-Session"] = client.get("/").text
        return client

    def test_discovery_does_not_load_handlers_or_expose_entry_points(self):
        client = self.client()
        with patch.object(skills, "import_module") as load:
            rows = client.get(self.url).json()
            self.assertEqual(len(rows), 14)
            self.assertEqual({s["id"]: s["version"] for s in rows if s["enabled"]}, self.pinned)
            self.assertEqual({s["id"] for s in rows if not s["required"]},
                             {"history-search", "code-analysis", "case-repair", "ui-automation",
                              "api-testing", "parallel-review"})
            for row in rows:
                self.assertEqual(set(row), {"id", "version", "name", "description", "permissions",
                                            "enabled", "required"})
                skill = skills.require(self.pinned, row["id"], grants=set(row["permissions"]))
                self.assertEqual(skill.name, row["name"])
            load.assert_not_called()

    def test_settings_are_project_local_and_existing_cycles_keep_their_pin(self):
        # Simulate a v10 workspace created before skills were introduced.
        with self.ws.transaction(write=True) as db:
            db.execute("DROP TABLE disabled_skills")
        self.ws = Workspace(self.home)
        client = self.client()
        url = self.url + "/ui-automation"
        setting = dict(version=self.pinned["ui-automation"], enabled=False)
        for _ in range(2):
            self.assertFalse(client.put(url, json=setting).json()["enabled"])
        with Workspace(self.home).transaction() as db:
            current = skills.snapshot(db, self.project)
            self.assertNotIn("ui-automation", current)
            self.assertEqual(skills.snapshot(db, self.other), self.pinned)
        with self.assertRaisesRegex(Conflict, "未启用"):
            skills.require(current, "ui-automation", grants={"browser"})
        skills.require(self.pinned, "ui-automation", grants={"browser"})
        self.assertTrue(client.put(url, json=setting | dict(enabled=True)).json()["enabled"])
        with self.ws.transaction() as db:
            self.assertEqual(skills.snapshot(db, self.project), self.pinned)

    def test_api_rejects_invalid_settings_and_cannot_invoke(self):
        client = self.client()
        url = self.url + "/history-search"
        setting = dict(version=self.pinned["history-search"], enabled=False)
        invalid = self.url.replace(self.project, "missing")
        self.assertEqual(client.get(invalid).status_code, 409)
        for path, update, expected in (
            (invalid + "/history-search", setting, 409),
            (self.url + "/unknown", setting, 409),
            (self.url + "/coverage-check", dict(version=self.pinned["coverage-check"], enabled=False), 409),
            (url, setting | dict(version="0.1.0"), 409),
            (url, setting | dict(enabled=0), 422),
            (url, setting | dict(handler="custom"), 422),
        ):
            with self.subTest(path=path, update=update):
                self.assertEqual(client.put(path, json=update).status_code, expected)
        self.assertEqual(client.post(url, json=setting).status_code, 405)
        with self.ws.transaction() as db:
            self.assertEqual(skills.snapshot(db, self.project), self.pinned)

    def test_invoke_checks_registry_version_and_grants_before_import(self):
        with patch.object(skills, "import_module") as load:
            for pins, sid, grants in (
                ({"custom.run": "1.0.0"}, "custom.run", {"project"}),
                ({}, "history-search", {"project"}),
                (self.pinned | {"test-report": "0.9.0"}, "test-report", {"project"}),
                (self.pinned, "test-planning", set()),
                (self.pinned, "ui-automation", {"http", "project"}),
                (self.pinned, "api-testing", {"browser", "project"}),
                (self.pinned, "parallel-review", {"project"}),
                (self.pinned, "code-analysis", {"project"}),
            ):
                with self.subTest(sid=sid), self.assertRaises(Conflict):
                    skills.invoke(pins, sid, grants=grants)
            load.assert_not_called()

    def test_invoke_routes_to_the_registered_history_search(self):
        with self.ws.transaction(write=True) as db:
            db.execute("INSERT INTO designs(id,project_id,requirement,status) VALUES('d',?,'订单','ready')",
                       (self.project,))
            db.execute("INSERT INTO points(id,design_id,title,criteria) VALUES('p','d','订单','[]')")
            case = Case(title="订单详情", precondition="", steps=[dict(action="打开订单", expected="显示金额")])
            cid = insert_case(db, "p", case, number="TC-1")
        self.ws.edit_case("d", cid, 1, case, True)
        with self.ws.transaction() as db, patch.object(skills, "import_module", wraps=import_module) as load:
            found = skills.invoke(self.pinned, "history-search", db, self.project, query="TC-1", grants={"project"})
            self.assertEqual([item["case_id"] for item in found], [cid])
            load.assert_called_once_with(".delegate_scope", skills.__package__)

    def test_unavailable_handler_stops_at_the_selected_skill(self):
        with patch.object(skills, "import_module", side_effect=ImportError) as load:
            with self.assertRaisesRegex(Conflict, "无法加载内置技能「浏览器自动化」"):
                skills.invoke(self.pinned, "ui-automation", grants={"browser"})
            load.assert_called_once_with(".controller_actions", skills.__package__)

    def test_registered_handlers_resolve_and_evidence_review_verifies_steps(self):
        for sid in self.pinned:
            with self.subTest(skill=sid):
                skill = skills.require(self.pinned, sid, grants={"project", "code", "browser", "http", "review"})
                module, method = skill._entry.split(".")
                self.assertTrue(callable(getattr(import_module("." + module, skills.__package__), method)))
        case = dict(steps=[dict(method="GET", path="/order")])
        result = dict(status="passed", summary="通过", steps=[])
        status, _ = skills.invoke(self.pinned, "evidence-review", case, result, grants={"project"})
        self.assertEqual(status, "unverified")
        result["steps"].append(dict(method="GET", path="/order", status="passed", index=1))
        status, _ = skills.invoke(self.pinned, "evidence-review", case, result, grants={"project"})
        self.assertEqual(status, "passed")
