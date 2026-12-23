"""Offline migration, recovery and authenticated task output replay."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from apps.api.app.personal import agent_api, agent_store, node_store
from apps.api.app.personal.api import create_app
from apps.api.app.personal.storage import Workspace


class OutputTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ws = Workspace(self.home)
        self.task = dict(id="a", turn_id="turn", attempt="run")
        with self.ws.transaction(write=True) as db:
            db.execute("INSERT INTO models VALUES('model','fixture','https://example.com/v1','external',1,'now')")
            db.execute("INSERT INTO projects VALUES('p','project')")
            for tid in ("a", "b"):
                db.execute("""INSERT INTO agent_tasks
                    (id, project_id, title, mode, status, controller, analyst, generator,
                     max_calls, max_tokens, turn_id, attempt)
                    VALUES (?, 'p', 'task', 'auto', 'ready', 'model', 'model', 'model',
                            0, 0, 'turn', 'run')""", (tid,))

    def client(self):
        origin = "http://127.0.0.1:17658"
        (self.home / "personal.html").write_text("__PERSONAL_SESSION__")
        for folder in ("fonts", "assets"):
            (self.home / folder).mkdir()
        # Leave lifespan workers stopped. Output subscriptions never start work.
        client = TestClient(create_app(self.ws, self.home, origin), base_url=origin)
        self.addCleanup(client.close)
        client.headers["X-Personal-Session"] = client.get("/").text
        return client

    def emit(self, db, node, kind="activity.started", *, parent=None, task=None, **kwargs):
        return node_store.append(db, task or self.task, activity_id=node, parent_activity_id=parent,
                                 role="analyst", label="需求分析", kind=kind, **kwargs)

    def test_upgrade_preserves_old_steps_and_backs_up_v6(self):
        with self.ws.transaction(write=True) as db:
            agent_store.event(db, "a", "ready", "本轮已完成")
            before = agent_store.detail(db, "a")
            db.execute("DROP TABLE agent_output")
            db.execute("PRAGMA user_version=6")
        upgraded = Workspace(self.home)
        with upgraded.transaction(write=True) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 11)
            self.assertEqual(node_store.events(db, "a"), [])
            self.emit(db, "first")
        with Workspace(self.home).transaction() as db:
            self.assertEqual(agent_store.detail(db, "a"), before)
            self.assertEqual(len(node_store.events(db, "a")), 1)
        self.assertEqual(len(list(self.home.glob("before-v7-*.sqlite3"))), 1)

    def test_close_interrupted_run_once_children_first(self):
        with self.ws.transaction(write=True) as db:
            self.emit(db, "parent")
            self.emit(db, "done", parent="parent")
            self.emit(db, "done", "activity.completed", parent="parent")
            self.emit(db, "child", parent="parent")
            self.emit(db, "child", "output.delta", parent="parent", text="片段")
            self.emit(db, "parent", task=dict(self.task, attempt="another"))
            self.emit(db, "parent", task=dict(self.task, id="b"))
        with Workspace(self.home).transaction(write=True) as db:
            node_store.finish_open(db, "a", "run", "activity.unknown", "已中断")
            node_store.finish_open(db, "a", "run", "activity.failed", "重复恢复")
            rows = node_store.events(db, "a")[6:]
            self.assertEqual([r["activity_id"] for r in rows], ["child", "parent"])
            self.assertEqual(rows[0]["parent_activity_id"], "parent")
            self.assertTrue(all(r["kind"] == "activity.unknown" and r["run_id"] == "run" for r in rows))
            self.assertEqual(len(node_store.events(db, "b")), 1)

    def test_session_origin_cursor_and_limit(self):
        client = self.client()
        for path in ("/local/v1/tasks/a/output", "/local/v1/tasks/a/output/stream"):
            self.assertEqual(client.get(path, headers={"X-Personal-Session": "stale"}).status_code, 403)
            self.assertEqual(client.get(path, headers={"Origin": "http://other.invalid"}).status_code, 403)
            self.assertEqual(client.get(path.replace("/a/", "/missing/")).status_code, 409)
            for cursor in (-1, 2**63):
                self.assertEqual(client.get(path, params={"after": cursor}).status_code, 422)
        for limit in (0, 501):
            self.assertEqual(client.get("/local/v1/tasks/a/output", params={"limit": limit}).status_code, 422)

    def test_stop_closes_scheduled_join_and_active_dependencies(self):
        with self.ws.transaction(write=True) as db:
            self.emit(db, "first")
            self.emit(db, "first", "activity.dependencies", detail='{"requires":["other"]}')
            self.emit(db, "join", "activity.pending")
            self.emit(db, "join", "activity.dependencies", detail='{"requires":["first"]}')
            node_store.finish_open(db, "a", "run", "activity.stopped", "已停止")
            self.assertEqual([r["activity_id"] for r in node_store.events(db, "a")
                              if r["kind"] == "activity.stopped"], ["join", "first"])

    async def test_open_monitor_follows_late_edits_after_completion_until_disconnect(self):
        request = AsyncMock()
        request.is_disconnected.return_value = False
        with self.ws.transaction(write=True) as db:
            self.emit(db, "node", "activity.completed")
        page = agent_api._output_page(self.ws, "a", 0)
        self.assertTrue(page[1])
        stream = agent_api._stream_output(self.ws, request, "a", 0, page, watch=True)
        self.assertIn("activity.completed", await anext(stream))
        with self.ws.transaction(write=True) as db:
            self.emit(db, "review", "case.updated", text="已编辑")
        self.assertIn("case.updated", await anext(stream))
        request.is_disconnected.return_value = True
        self.assertIsNone(await anext(stream, None))

    def test_sse_drains_multiple_pages_and_resumes_by_global_cursor(self):
        client = self.client()
        path = "/local/v1/tasks/a/output"
        body = "第一行\r\ndata: 第二行" + "长" * 500
        with self.ws.transaction(write=True) as db:
            cursor = self.emit(db, "node")
            self.emit(db, "other", task=dict(self.task, id="b"))
            for _ in range(200):
                self.emit(db, "node", "output.delta", text=body, detail="进度", item_id="message")
            self.emit(db, "node", "activity.completed")
            before = agent_store.detail(db, "a")
        self.assertEqual(len(client.get(path).json()), 200)
        page = client.get(path, params={"after": cursor, "limit": 500}).json()
        self.assertEqual(len(page), 201)
        self.assertEqual(page[0]["text"], body)
        self.assertEqual(page[0]["item_id"], "message")
        self.assertEqual(page[0]["detail"], "进度")
        self.assertTrue(page[0]["created_at"].endswith("Z"))
        response = client.get(path + "/stream", params={"after": cursor})
        self.assertTrue(response.headers["content-type"].startswith("text/event-stream"))
        self.assertEqual(response.headers["cache-control"], "no-store")
        frames = response.text.split("\n\n")
        self.assertEqual(frames[-2:], ["event: end\ndata: {}", ""])
        self.assertEqual(len(frames) - 2, len(page))
        for event, frame in zip(page, frames):
            identifier, data = frame.split("\n")
            self.assertEqual(identifier, f"id: {event['seq']}")
            self.assertEqual(json.loads(data.removeprefix("data: ")), event)
            self.assertEqual(event["task_id"], "a")
        self.assertEqual(client.get(path + "/stream", params={"after": page[-1]["seq"]}).text,
                         "event: end\ndata: {}\n\n")
        with self.ws.transaction() as db:
            self.assertEqual(agent_store.detail(db, "a"), before)
            self.assertEqual(node_store.events(db, "a", cursor, 500), page)

    def live_stream(self, request):
        with self.ws.transaction(write=True) as db:
            agent_store.state(db, "a", "running")
            self.emit(db, "node")
        request.is_disconnected.return_value = False
        page = agent_api._output_page(self.ws, "a", 0)
        return agent_api._stream_output(self.ws, request, "a", 0, page)

    async def test_stop_emits_final_activity_then_end(self):
        stream = self.live_stream(AsyncMock())
        self.assertIn("activity.started", await anext(stream))
        with self.ws.transaction(write=True) as db:
            node_store.finish_open(db, "a", "run", "activity.stopped", "用户停止")
            agent_store.state(db, "a", "stopped")
        self.assertIn("activity.stopped", await anext(stream))
        self.assertIn("event: end", await anext(stream))
        self.assertIsNone(await anext(stream, None))

    async def test_delete_cascades_and_ends_open_stream(self):
        stream = self.live_stream(AsyncMock())
        self.assertIn("activity.started", await anext(stream))
        with self.ws.transaction(write=True) as db:
            db.execute("DELETE FROM agent_tasks WHERE id='a'")
            self.assertFalse(node_store.events(db, "a"))
        self.assertIn("event: end", await anext(stream))
        self.assertIsNone(await anext(stream, None))

    async def test_idle_heartbeat_and_disconnect(self):
        request = AsyncMock()
        with patch.object(agent_api, "_HEARTBEAT_SECONDS", 0):
            stream = self.live_stream(request)
            self.assertIn("activity.started", await anext(stream))
            self.assertEqual(await anext(stream), ": heartbeat\n\n")
            request.is_disconnected.return_value = True
            self.assertIsNone(await anext(stream, None))
