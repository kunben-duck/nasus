"""Cycle replay never controls the browser or sends screenshots in SSE."""
from contextlib import closing
from io import BytesIO
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image

from apps.api.app.personal import cycle_events, cycle_frames
from apps.api.app.personal.storage import Workspace


def picture():
    out = BytesIO()
    Image.new("RGB", (30, 20), "navy").save(out, format="JPEG")
    return out.getvalue()


class CycleFrameTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ws = Workspace(self.home)
        self.image = picture()
        with self.ws.transaction(write=True) as db:
            db.execute("INSERT INTO projects VALUES('project','演示')")
            for cid in ("first", "second"):
                db.execute("""INSERT INTO test_cycles(id,project_id,status,revision,data,created_at,updated_at)
                              VALUES (?, 'project', 'running', 1, '{}', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)""",
                           (cid,))
            self.node(db)

    def node(self, db, cycle="first", node="one", run="initial", kind="activity.started", role="browser"):
        cycle_events.append(db, cycle, run, activity_id=node, parent_activity_id=run, role=role, label="浏览器",
                            kind=kind)

    def append(self, db, *, cycle="first", node="one", run="initial", **meta):
        jpeg = meta.pop("jpeg", self.image)
        fields = dict(step=1, phase="after", action="核对提示", assertion="可见", result="passed")
        return cycle_frames.append(db, cycle, run, node, "浏览器", fields | meta, jpeg)

    def frames(self, db, cycle="first"):
        return [json.loads(row["detail"]) for row in cycle_events.events(db, cycle) if row["kind"] == "browser.frame"]

    def test_upgrade_v9_preserves_http_history_and_backs_up_once(self):
        with self.ws.transaction(write=True) as db:
            self.node(db, cycle="second", node="http", kind="activity.completed", role="executor")
            original = cycle_events.events(db, "second")
            db.executescript("DROP TABLE cycle_frames; DROP TABLE cycle_frame_nodes; PRAGMA user_version=9;")
        with Workspace(self.home).transaction(write=True) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 10)
            self.append(db)
        with Workspace(self.home).transaction() as db:
            self.assertEqual(cycle_events.events(db, "second"), original)
            self.assertTrue(self.frames(db)[0]["has_image"])
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
        backup, = self.home.glob("before-v10-*.sqlite3")
        with closing(sqlite3.connect(backup)) as db:
            db.row_factory = sqlite3.Row
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 9)
            self.assertEqual(cycle_events.events(db, "second"), original)

    def test_authenticated_read_only_frame_replay_survives_restart(self):
        from apps.api.app.personal.api import create_app

        with self.ws.transaction(write=True) as db:
            self.append(db, action="点击 token=not-visible", assertion="密码=private-value", ignored="extra")
            self.node(db, kind="activity.completed")
            db.execute("UPDATE test_cycles SET status='awaiting_signoff'")
        origin = "http://127.0.0.1:17658"
        (self.home / "personal.html").write_text("__PERSONAL_SESSION__")
        for folder in ("fonts", "assets"):
            (self.home / folder).mkdir()
        client = TestClient(create_app(Workspace(self.home), self.home, origin), base_url=origin)
        self.addCleanup(client.close)
        path = "/local/v1/cycles/first/browser/one/frames/1"
        self.assertEqual(client.get(path).status_code, 403)
        client.headers["X-Personal-Session"] = client.get("/").text
        self.assertEqual(client.get(path, headers={"Origin": "http://other.invalid"}).status_code, 403)
        self.assertEqual(client.post(path).status_code, 405)
        for bad in (path.replace("first", "second"), path.replace("one", "two"), path[:-1] + "2"):
            self.assertEqual(client.get(bad).status_code, 409)
        self.assertEqual(client.get(path[:-1] + "0").status_code, 422)
        response = client.get(path)
        self.assertEqual(response.content, self.image)
        self.assertEqual(response.headers["content-type"], "image/jpeg")
        self.assertEqual(response.headers["cache-control"], "no-store")
        events = client.get("/local/v1/cycles/first/output/stream").text
        for secret in ("not-visible", "private-value", "extra", "base64", "/9j/"):
            self.assertNotIn(secret, events)
        self.assertIn("browser.frame", events)
        with self.ws.transaction() as db:
            data, = self.frames(db)
            self.assertEqual(data["source"], "playwright")
            self.assertTrue(data["has_image"])
            self.assertIn("已隐藏", data["action"])
            self.assertIn("已隐藏", data["assertion"])

    def test_parallel_indices_are_independent_and_late_or_mismatched_frames_are_ignored(self):
        with self.ws.transaction(write=True) as db:
            self.node(db, node="two")
            self.node(db, node="http", role="executor")
            self.node(db, kind="activity.dependencies")
            self.append(db, phase="before", result="info")
            self.append(db, node="two", result="failed")
            self.append(db, phase="live", result="info")
            self.append(db)
            self.node(db, kind="activity.completed")
            self.append(db)
            self.append(db, node="http")
            self.append(db, node="missing")
            self.append(db, run="changed")
            self.append(db, cycle="second")
            frames = self.frames(db)
            self.assertEqual([(f["id"], f["index"]) for f in frames],
                             [("one", 1), ("two", 1), ("one", 2), ("one", 3)])
            self.assertFalse(self.frames(db, "second"))
            db.execute("DELETE FROM test_cycles WHERE id='first'")
            for name in ("cycle_frames", "cycle_frame_nodes"):
                self.assertEqual(db.execute(f"SELECT count(*) FROM {name}").fetchone()[0], 0)

    def test_image_and_event_have_a_shared_commit_boundary(self):
        with self.assertRaises(RuntimeError), self.ws.transaction(write=True) as db:
            self.append(db)
            raise RuntimeError
        with self.ws.transaction(write=True) as db:
            self.assertEqual(self.frames(db), [])
            self.assertEqual(db.execute("SELECT count(*) FROM cycle_frames").fetchone()[0], 0)
            self.append(db)
            self.assertEqual(self.frames(db)[0]["index"], 1)

    def test_missing_invalid_and_oversize_images_keep_the_step_record(self):
        with self.ws.transaction(write=True) as db:
            for value in (None, b"not-an-image", self.image[:-2], b"x" * (cycle_frames.MAX_IMAGE + 1)):
                self.append(db, jpeg=value, result="unverified")
            self.append(db, result="failed")
            frames = self.frames(db)
            self.assertTrue(all(not f["has_image"] and f["image_note"] for f in frames[:-1]))
            self.assertEqual(frames[-1]["index"], 5)
            self.assertEqual(tuple(db.execute("SELECT position, size FROM cycle_frame_nodes").fetchone()),
                             (5, len(self.image)))
            self.assertEqual(db.execute("SELECT count(*) FROM cycle_frames").fetchone()[0], 1)

    def test_ordinary_images_cannot_use_emergency_capacity_or_overwrite_older_evidence(self):
        for limit, cycle, node in (("MAX_NODE", "first", "one"), ("MAX_CYCLE", "first", "two"),
                                   ("MAX_WORKSPACE", "second", "three")):
            with self.subTest(limit=limit), patch.object(cycle_frames, limit, len(self.image) * 2), \
                    self.ws.transaction(write=True) as db:
                if node != "one":
                    self.node(db, node=node, cycle=cycle)
                self.append(db)
                self.append(db, cycle=cycle, node=node)
                self.append(db, cycle=cycle, node=node, result="failed")
                self.append(db, cycle=cycle, node=node, result="unverified")
                frames = self.frames(db, cycle)
                self.assertEqual([row["has_image"] for row in frames[-3:]], [False, True, False])
                self.assertIn("容量", frames[-1]["image_note"])
                self.assertEqual(db.execute("SELECT sum(size) FROM cycle_frame_nodes").fetchone()[0],
                                 len(self.image) * 2)
                db.rollback()

    def test_live_sampling_preserves_the_first_and_last_frame_of_each_step(self):
        with patch.object(cycle_frames, "MAX_FRAMES", 3), patch.object(cycle_frames, "MAX_STEPS", 1), \
                self.ws.transaction(write=True) as db:
            self.append(db, phase="before", result="info")
            for _ in range(4):
                self.append(db, phase="live", result="info")
            self.append(db, result="failed")
            self.append(db)
            frames = self.frames(db)
            self.assertEqual([f["phase"] for f in frames], ["before", "live", "after"])
            self.assertEqual(frames[-1]["result"], "failed")
