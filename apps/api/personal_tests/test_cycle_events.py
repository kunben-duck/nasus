"""Local cycle evidence is independently replayable and observation never executes a test."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient

from apps.api.app.personal import agent_api, cycle_events
from apps.api.app.personal.storage import Workspace


class CycleEventTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ws = Workspace(self.home)
        with self.ws.transaction(write=True) as db:
            db.execute("INSERT INTO projects VALUES('project','测试项目')")
            for cycle_id in ('first', 'second'):
                db.execute("""INSERT INTO test_cycles
                    (id,project_id,status,revision,data,created_at,updated_at)
                    VALUES (?, 'project', 'awaiting_signoff', 3, '{}', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)""",
                    (cycle_id,))

    def append(self, db, node, kind="activity.started", *, cycle="first", run="initial", **fields):
        return cycle_events.append(db, cycle, run, activity_id=node, parent_activity_id=None if node == run else run,
                                   role="executor", label="回读验证", kind=kind, **fields)

    def client(self):
        from apps.api.app.personal.api import create_app
        origin = "http://127.0.0.1:17658"
        (self.home / "personal.html").write_text("__PERSONAL_SESSION__")
        for folder in ("assets", "fonts"):
            (self.home / folder).mkdir()
        # Intentionally leave lifespan workers stopped.
        client = TestClient(create_app(self.ws, self.home, origin), base_url=origin)
        self.addCleanup(client.close)
        client.headers["X-Personal-Session"] = client.get("/").text
        return client

    def test_read_only_replay_is_guarded_paginated_and_cycle_scoped(self):
        client = self.client()
        path = "/local/v1/cycles/first/output"
        for route in (path, path + "/stream"):
            self.assertEqual(client.get(route, headers={"X-Personal-Session": "expired"}).status_code, 403)
            self.assertEqual(client.get(route, headers={"Origin": "http://other.invalid"}).status_code, 403)
            self.assertEqual(client.get(route.replace("/first/", "/missing/")).status_code, 409)
            for invalid in (-1, 2**63):
                self.assertEqual(client.get(route, params={"after": invalid}).status_code, 422)
        for invalid in (0, 501):
            self.assertEqual(client.get(path, params={"limit": invalid}).status_code, 422)

        with self.ws.transaction(write=True) as db:
            cursor = self.append(db, "initial")
            self.append(db, "initial", cycle="second")
            for i in range(200):
                self.append(db, "step", "execution.step", text="已验证\r\ndata: 保持正文",
                            item_id=str(i), detail=json.dumps({"index": i + 1, "status": "passed"}))
            self.append(db, "initial", "activity.completed")
        self.assertEqual(len(client.get(path).json()), 200)
        page = client.get(path, params={"after": cursor, "limit": 500}).json()
        self.assertEqual(len(page), 201)
        self.assertTrue(all(e["task_id"] == "first" and e["run_id"] == e["turn_id"] == "initial" for e in page))
        response = client.get(path + "/stream", params={"after": cursor})
        self.assertEqual(response.headers["cache-control"], "no-store")
        frames = response.text.split("\n\n")
        self.assertEqual(frames[-2:], ["event: end\ndata: {}", ""])
        self.assertEqual(frames[:-2], [f"id: {e['seq']}\ndata: " + json.dumps(e, ensure_ascii=False, separators=(",", ":"))
                                      for e in page])
        self.assertEqual(client.get(path + "/stream", params={"after": page[-1]["seq"]}).text,
                         "event: end\ndata: {}\n\n")
        with self.ws.transaction() as db:
            self.assertEqual(tuple(db.execute("SELECT revision,status,data FROM test_cycles WHERE id='first'").fetchone()),
                             (3, "awaiting_signoff", "{}"))
            self.assertEqual(db.execute("SELECT count(*) FROM agent_output").fetchone()[0], 0)

    def test_abort_only_open_nodes_for_the_interrupted_run_once(self):
        with self.ws.transaction(write=True) as db:
            self.append(db, "initial")
            self.append(db, "done")
            self.append(db, "done", "activity.completed")
            self.append(db, "test")
            self.append(db, "test", "activity.dependencies", detail='{"requires":["done"]}')
            self.append(db, "test", "execution.step", text="已通过")
            self.append(db, "report", "activity.pending")
            self.append(db, "report", "activity.dependencies", detail='{"requires":["test"]}')
            self.append(db, "test", cycle="second")
            cursor = self.append(db, "test", run="retry")
            cycle_events.finish_open(db, "first", "initial", "activity.unknown", "执行中断")
            cycle_events.finish_open(db, "first", "initial", "activity.failed", "再次恢复")
            rows = cycle_events.events(db, "first", cursor)
            self.assertEqual([e["activity_id"] for e in rows], ["report", "test", "initial"])
            self.assertTrue(all(e["kind"] == "activity.unknown" and e["run_id"] == "initial" for e in rows))
            self.assertEqual(len(cycle_events.events(db, "second")), 1)

    def test_rollback_never_publishes_a_phantom_result(self):
        with self.assertRaises(RuntimeError), self.ws.transaction(write=True) as db:
            self.append(db, "test", "execution.step", text="临时结果")
            raise RuntimeError
        with self.ws.transaction() as db:
            self.assertFalse(cycle_events.events(db, "first"))

    async def test_watch_receives_regression_and_signoff_after_initial_run_and_stops_on_delete(self):
        request = AsyncMock()
        request.is_disconnected.return_value = False
        with self.ws.transaction(write=True) as db:
            self.append(db, "initial", "activity.completed")
        page = cycle_events._page(self.ws, "first", 0)
        self.assertTrue(page[1])
        stream = agent_api._stream_output(self.ws, request, "first", 0, page, watch=True, load_page=cycle_events._page)
        self.assertIn("initial", await anext(stream))
        with self.ws.transaction(write=True) as db:
            self.append(db, "regression", run="regression")
            self.append(db, "release", "activity.completed", run="regression", text="人工签署")
        self.assertIn('"run_id":"regression"', await anext(stream))
        self.assertIn("人工签署", await anext(stream))
        with self.ws.transaction(write=True) as db:
            db.execute("DELETE FROM test_cycles WHERE id='first'")
            self.assertFalse(cycle_events.events(db, "first"))
        self.assertIn("event: end", await anext(stream))
        self.assertIsNone(await anext(stream, None))
