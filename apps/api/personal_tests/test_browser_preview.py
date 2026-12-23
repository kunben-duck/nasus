"""Exercise the real local app, session-scoped browser writer and evidence replay."""
import asyncio
import base64
from io import BytesIO
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image

from apps.api.app.personal import browser_preview, node_store
from apps.api.app.personal.storage import Workspace
from apps.api.app.personal.api import create_app


def picture(fmt="PNG", size=(8, 4)):
    stream = BytesIO()
    Image.new("RGB", size, (10, 60, 90)).save(stream, format=fmt)
    return base64.b64encode(stream.getvalue()).decode()


class BrowserTests(unittest.TestCase):
    path = "/local/v1/tasks/a/browser"

    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ws = Workspace(self.home)
        with self.ws.transaction(write=True) as db:
            db.execute("INSERT INTO models VALUES('m','test','https://example.com/v1','external',1,'now')")
            db.execute("INSERT INTO projects VALUES('p','project')")
            db.execute("""INSERT INTO agent_tasks
                       (id, project_id, title, mode, status, controller, analyst, generator,
                        max_calls, max_tokens, turn_id, attempt)
                       VALUES ('a', 'p', 'task', 'auto', 'ready', 'm', 'm', 'm', 0, 0, 'turn', 'run')""")
            node_store.append(db, dict(id="a", turn_id="turn", attempt="run"), activity_id="run",
                              parent_activity_id=None, role="controller", label="nasus", kind="activity.started")
        (self.home / "personal.html").write_text("__PERSONAL_SESSION__")
        for folder in ("fonts", "assets"):
            (self.home / folder).mkdir()
        self.client = self.new_client()

    def new_client(self):
        origin = "http://127.0.0.1:17658"
        client = TestClient(create_app(self.ws, self.home, origin), base_url=origin)
        self.addCleanup(client.close)
        client.headers["X-Personal-Session"] = client.get("/").text
        return client

    def events(self):
        with self.ws.transaction() as db:
            return node_store.events(db, "a")[1:]

    def start(self, source="playwright", **kwargs):
        return self.client.post(self.path, json={"run_id": "run", "source": source}, **kwargs)

    def connect(self, source="playwright"):
        started = self.start(source)
        self.assertEqual(started.status_code, 200, started.text)
        session = started.json()
        self.local = self.path + "/" + session["id"]
        self.external = self.local.replace("/local/", "/preview/")
        self.headers = {"X-Nasus-Preview": session["token"], "X-Personal-Session": ""}
        return session

    def test_credential_scope_origin_and_idempotent_creation(self):
        self.assertEqual(self.start(headers={"X-Personal-Session": ""}).status_code, 403)
        key = {"Idempotency-Key": "idempotent"}
        first = self.start(headers=key).json()
        self.assertEqual(first, self.start(headers=key).json())
        self.assertEqual(self.start().status_code, 409)
        external = "/preview/v1/tasks/a/browser/" + first["id"]
        body = {"index": 1, "action": "打开页面", "image": picture()}
        headers = {"X-Nasus-Preview": first["token"], "X-Personal-Session": ""}
        for extra in ({"Origin": "https://remote.invalid"}, {"Sec-Fetch-Site": "cross-site"},
                      {"Host": "example.org"}, {"X-Nasus-Preview": "invalid"}):
            self.assertEqual(self.client.post(external, headers=headers | extra, json=body).status_code, 403)
        for path in (external.replace("/a/", "/b/"), external + "wrong"):
            self.assertEqual(self.client.post(path, headers=headers, json=body).status_code, 403)
        self.assertEqual(self.client.post(external, json=body).status_code, 403)
        self.assertEqual(self.client.post(external, headers=headers, json=body).status_code, 200)
        local = self.path + "/" + first["id"]
        self.assertEqual(self.client.get(local + "/frames/1", headers=headers).status_code, 403)
        self.assertEqual(self.client.post(local + "/stop", headers=headers).status_code, 403)
        self.assertEqual(self.client.post(local + "/stop").status_code, 200)
        self.assertEqual(self.client.post(external, headers=headers, json=body | {"index": 2}).status_code, 409)
        self.assertNotIn(first["token"], str(self.events()))

    def test_live_images_and_failed_assertion_are_retained_without_model_access(self):
        session = self.connect()
        png = picture()
        jpeg = picture("JPEG")
        body = {"index": 1, "action": "填写内容", "image": png}
        failure = {"index": 2, "action": "POST 保存", "image": jpeg, "assertion": "标题不变", "result": "failed"}
        last = {"index": 3, "action": "结束检查", "result": "passed", "end": True}
        for data in (body, body, failure, last, last):
            response = self.client.post(self.external, headers=self.headers, json=data)
            self.assertEqual(response.json(), {"ok": True})
        rows = self.events()
        self.assertEqual([r["kind"] for r in rows],
                         ["activity.started", "browser.frame", "browser.frame", "browser.frame", "activity.failed"])
        self.assertEqual({r["activity_id"] for r in rows}, {session["id"]})
        self.assertEqual({r["parent_activity_id"] for r in rows}, {"run"})
        self.assertEqual(json.loads(rows[2]["detail"]), {
            "id": session["id"], "source": "playwright", "index": 2, "action": "POST 保存",
            "assertion": "标题不变", "result": "failed", "has_image": True})
        self.assertNotIn(png, str(rows))
        self.assertNotIn(jpeg, str(rows))
        for i, fmt, original in ((1, "png", png), (2, "jpeg", jpeg)):
            img = self.client.get(f"{self.local}/frames/{i}")
            self.assertEqual(img.headers["content-type"], "image/" + fmt)
            self.assertEqual(img.content, base64.b64decode(original))
            self.assertEqual(img.headers["cache-control"], "no-store")
        self.assertEqual(self.client.get(self.local.replace("/a/", "/b/") + "/frames/1").status_code, 409)
        self.assertEqual(self.client.get(self.local + "/frames/3").status_code, 409)
        with self.ws.transaction(write=True) as db:
            self.assertFalse(db.execute("SELECT * FROM agent_calls").fetchall())
            db.execute("DELETE FROM agent_tasks WHERE id='a'")
            for table in ("browser_sessions", "browser_frames", "agent_output"):
                self.assertEqual(db.execute("SELECT COUNT(*) FROM " + table).fetchone()[0], 0)

    def test_tab_rejects_invalid_data_then_continues(self):
        self.connect("tab")
        body = {"index": 1, "action": "核对\npassword=private"}
        self.assertEqual(self.client.post(self.external, headers=self.headers, json=body).status_code, 403)
        for bad in ({"index": 2}, {"index": True}, {"image": "not-base64"}, {"image": picture("GIF")},
                    {"image": picture(size=(4097, 1))}, {"image": "A" * 1_400_000}, {"unknown": "ignore"},
                    {"action": " "}, {"assertion": "a" * 501}):
            self.assertEqual(self.client.post(self.local, json=body | bad).status_code, 409)
        self.assertEqual(len(self.events()), 1)
        self.assertEqual(self.client.post(self.local, json=body).status_code, 200)
        self.assertNotIn("private", str(self.events()))
        self.assertEqual(self.client.post(self.local, json=body | {"action": "覆盖"}).status_code, 409)
        self.assertEqual(self.client.post(self.local, json={"index": 2, "action": "完成", "end": True}).status_code, 200)
        self.assertEqual(self.events()[-1]["kind"], "activity.completed")
        self.assertEqual(self.start().status_code, 200)

    def test_storage_limits_are_enforced_before_recording(self):
        self.connect()
        body = {"index": 1, "action": "保存", "image": picture()}
        for name in ("MAX_SESSION", "MAX_TASK", "MAX_WORKSPACE", "MAX_FRAMES"):
            with patch.object(browser_preview, name, 0):
                self.assertEqual(self.client.post(self.local, json=body).status_code, 409)
        self.assertEqual(len(self.events()), 1)
        self.assertEqual(self.client.post(self.local, json=body).status_code, 200)

    def test_stop_and_turn_change_revoke_preview_and_never_reopen_old_runs(self):
        self.connect()
        with self.ws.transaction(write=True) as db:
            db.execute("UPDATE agent_tasks SET turn_id='next' WHERE id='a'")
        self.assertEqual(self.events()[-1]["kind"], "activity.stopped")
        self.assertEqual(self.client.post(self.local, json={"index": 1, "action": "迟到"}).status_code, 409)
        self.assertEqual(self.start().status_code, 409)
        with self.ws.transaction(write=True) as db:
            db.execute("UPDATE agent_tasks SET turn_id='turn',status='running' WHERE id='a'")
        session = self.connect()
        with self.ws.transaction(write=True) as db:
            node_store.finish_open(db, "a", "run", "activity.stopped", "停止")
            db.execute("UPDATE agent_tasks SET status='stopped' WHERE id='a'")
        ended = [e for e in self.events() if e["activity_id"] == session["id"] and e["kind"] == "activity.stopped"]
        self.assertEqual(len(ended), 1)
        self.assertEqual(self.start().status_code, 409)

    def test_expiry_and_restart(self):
        self.connect()
        with patch.object(browser_preview, "time", return_value=4_000_000_000):
            self.assertEqual(self.client.post(self.local, json={"index": 1, "action": "迟到"}).status_code, 409)
            self.connect()
        self.assertEqual(self.events()[-2]["kind"], "activity.stopped")
        async def restart():
            async with browser_preview.lifecycle(self.ws):
                self.assertEqual(self.events()[-1]["kind"], "activity.stopped")
        asyncio.run(restart())
        self.assertEqual(self.client.post(self.external, headers=self.headers,
                                          json={"index": 1, "action": "迟到"}).status_code, 409)

    def test_disabled_mode_blocks_writes(self):
        self.connect()
        with patch.dict(os.environ, {"NASUS_PERSONAL_DISABLE_AGENT": "1"}):
            client = self.new_client()
            for path in (self.path, self.local, self.external, self.local + "/stop"):
                self.assertEqual(client.post(path, json={}).status_code, 409)

    def test_v7_upgrade_preserves_prior_replay(self):
        with self.ws.transaction(write=True) as db:
            db.executescript("""DROP TRIGGER browser_revoke;
                                DROP TABLE browser_frames;
                                DROP TABLE browser_sessions;
                                PRAGMA user_version=7;""")
        with Workspace(self.home).transaction() as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 11)
            self.assertEqual(len(node_store.events(db, "a")), 1)
        backup = next(self.home.glob("before-v8-*.sqlite3"))
        db = sqlite3.connect(backup)
        self.addCleanup(db.close)
        self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 7)
