"""Privacy, retention, isolation and local HTTP contracts for model diagnostics."""
import json
from pathlib import Path
import sqlite3
from threading import Event
from concurrent.futures import ThreadPoolExecutor, wait
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from apps.api.app.personal import model_logs, model_log_store
from apps.api.app.personal.api import create_app
from apps.api.app.personal.launcher import backup_database
from apps.api.app.personal.storage import Workspace

URL = httpx.URL("http://localhost:60091/chat/completions")
CONTENT = "original-conversation"
BODY = {"model": "chat", "messages": [{"role": "user", "content": CONTENT}]}
ANSWER = {"choices": [{"message": {"role": "assistant", "content": "你好"}, "finish_reason": "stop"}]}


class ModelLogs(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory()))
        self.ws = Workspace(self.home)
        self.store = self.ws.model_logs

    def emit(self, label="node"):
        with model_logs.bind(self.ws, source="cycle", project_id="project", run_id="run", task_id="task",
                             role="analyst", activity_id=label):
            with model_logs.attempt(URL, "", BODY) as call:
                call.headers(200)
                call.response(ANSWER)
                return call.id

    def test_opt_in_cannot_reveal_past_requests_or_contaminate_backup(self):
        first = self.emit()
        self.assertFalse(self.store.detail(first)["detailed"])
        self.assertNotIn(CONTENT.encode(), self.store.path.read_bytes())
        self.store.configure(detailed=True, retention_days=3)
        second = self.emit()
        self.assertIsNone(self.store.detail(first)["request"])
        self.assertEqual(self.store.detail(second)["request"], BODY)
        self.assertNotIn("request", self.store.list()["items"][0])
        self.assertNotIn(CONTENT.encode(), backup_database(self.ws, self.home).read_bytes())
        self.store.configure(detailed=False, retention_days=3)
        third = self.emit()
        restarted = Workspace(self.home).model_logs
        self.assertEqual(restarted.detail(second)["response"], ANSWER)
        self.assertIsNone(restarted.detail(third)["response"])
        self.assertEqual(restarted.list()["settings"], {"detailed": False, "retention_days": 3})

    def test_redacts_before_persisting_nested_arguments_stream_private_text_and_headers(self):
        self.store.configure(detailed=True, retention_days=7)
        marker = "hidden-MARKER"
        key = "synthetic_value"
        request = {
            "model": "chat", "api_key": key, "cookies": marker, "access_token": marker,
            "messages": [{"role": "user", "content": [
                {"type": "text", "text": "context\nAuthorization: Bearer " + marker},
                {"type": "image_url", "image_url": {"url": marker}}]},
                {"role": "tool", "content": json.dumps({"password": marker, "public": "test"})}],
        }
        with model_logs.bind(self.ws, source="ui", role="controller"):
            with model_logs.attempt(URL, key, request) as call:
                call.headers(200, key)
                for text, args in [("公开<th", '{"pass'), ("ink>" + marker, 'word":"hid'),
                                   ("</think>" + key, 'den-MARKER"}')]:
                    delta = {"content": text, "tool_calls": [{"index": 0, "function": {"arguments": args}}]}
                    call.frame({"choices": [{"delta": delta}]})
                call.response({"choices": [{"message": {"content": "公开<think>" + marker + "</think>" + key,
                                                      "reasoning_content": marker}}]})
                live = self.store.detail(call.id)
                self.assertEqual(live["frame_count"], 3)
                self.assertEqual(live["status"], "running")
        detail = self.store.detail(call.id)
        self.assertIn("公开", str(detail))
        self.assertIn("public", str(detail))
        self.assertIn("context", str(detail))
        for pattern in [marker, key, "den-MARKER", "hid\""]:
            self.assertNotIn(pattern, str(live))
            self.assertNotIn(pattern, str(detail))
            self.assertNotIn(pattern.encode(), self.store.path.read_bytes())
        self.assertEqual(request["api_key"], key)

    def test_partial_key_in_interrupted_sse_and_body_limits(self):
        self.store.configure(detailed=True, retention_days=1)
        with model_logs.bind(self.ws, source="chat"), model_logs.attempt(URL, "very-private-secret", BODY) as call:
            call.frame({"choices": [{"delta": {"content": "开头<think>隐藏</think>very-private-"}}]})
            call.failure("read_timeout", "响应中断", unknown=True)
        self.assertNotIn("very-private", str(self.store.detail(call.id)))
        self.assertNotIn(b"very-private", self.store.path.read_bytes())
        with patch.object(model_logs, "MAX_FRAMES", 1):
            with model_logs.bind(self.ws, source="chat"), model_logs.attempt(URL, "", BODY) as log:
                log.frame({"choices": [{"delta": {"content": "ok"}}]})
                log.frame("[DONE]")
                log.response(ANSWER)
        data = self.store.detail(log.id)
        self.assertEqual((data["truncated"], data["frame_count"], len(data["frames"])), (True, 2, 1))
        self.assertEqual(data["response"], ANSWER)

    def test_concurrent_siblings_and_nested_role_inheritance(self):
        with ThreadPoolExecutor(max_workers=6) as executor:
            ids = list(executor.map(self.emit, [f"branch-{i}" for i in range(12)]))
        self.assertEqual(len(set(ids)), 12)
        for i, identifier in enumerate(ids):
            rows = self.store.list(project_id="project", task_id="task", run_id="run", activity_id=f"branch-{i}",
                                   role="analyst", model="CHAT", status="success", source="cycle")["items"]
            self.assertEqual([item["id"] for item in rows], [identifier])
        self.assertFalse(self.store.list(run_id="different")["items"])
        with model_logs.bind(self.ws, task_id="task", run_id="run", activity_id="browser", source="ui"):
            with model_logs.bind(role="visual"):
                with model_logs.attempt(URL, "", BODY) as row:
                    row.headers(200)
                    row.response(ANSWER)
                model_logs.failure("verification", "操作不在允许范围")
        self.assertEqual(self.store.detail(row.id)["role"], "visual")
        self.assertEqual(len(self.store.list(task_id="task", error_code="verification", status="error")["items"]), 1)

    def test_slow_local_transaction_does_not_drop_worker_or_block_model_io(self):
        started = Event()

        def worker():
            started.set()
            return self.emit("second")

        with ThreadPoolExecutor(max_workers=2) as executor:
            with self.store._db() as db:
                db.execute("UPDATE preferences SET detailed=1")
                queued = executor.submit(worker)
                self.assertTrue(started.wait(5))
                # A local writer can take longer than SQLite's external lock timeout.
                self.assertFalse(wait([queued], timeout=0.7).done)
            identifier = queued.result(timeout=5)
            self.assertEqual(self.store.detail(identifier)["activity_id"], "second")
            # The log database must remain available throughout model streaming.
            with model_logs.bind(self.ws, source="ui"), model_logs.attempt(URL, "", BODY) as active:
                active.frame({"choices": [{"delta": {"content": "首帧"}}]})
                row = executor.submit(self.store.detail, active.id).result(timeout=5)
                self.assertEqual((row["status"], row["frame_count"]), ("running", 1))
                self.assertTrue(executor.submit(self.emit, "parallel").result(timeout=5))
                active.response(ANSWER)

    def test_expiry_after_restart_and_settings_and_capacity(self):
        self.store.configure(detailed=True, retention_days=7)
        with patch.object(model_log_store, "time", return_value=1000000):
            identifier = self.emit()
        with patch.object(model_log_store, "time", return_value=1000000 + 2 * 86400):
            self.store.cleanup()
            self.assertIsNotNone(self.store.detail(identifier))
            self.store.configure(detailed=False, retention_days=1)
            self.assertIsNone(self.store.detail(identifier))
            second = self.emit()
        self.assertIsNone(Workspace(self.home).model_logs.detail(second))
        with patch.object(model_log_store, "MAX_ROWS", 2):
            ids = [self.emit() for _ in range(3)]
            self.assertEqual([r["id"] for r in self.store.list()["items"]], ids[2:0:-1])
        self.store.configure(detailed=True, retention_days=1)
        with patch.object(model_log_store, "MAX_BYTES", 320):
            for _ in range(3):
                self.emit()
            self.assertEqual(len(self.store.list()["items"]), 1)

    def test_clear_in_flight_and_handle_interrupted_process(self):
        self.store.configure(detailed=True, retention_days=7)
        with model_logs.bind(self.ws, source="connect"):
            with model_logs.attempt(URL, "", BODY) as log:
                log.frame({"choices": [{"delta": {"content": "public"}}]})
                self.assertEqual(self.store.clear(), 1)
                log.response(ANSWER)
            model_logs.failure("invalid", "未通过")
        self.assertIsNone(self.store.detail(log.id))
        identifier = self.emit()
        with self.store._db() as db:
            db.execute("UPDATE calls SET summary=json_set(summary,'$.status','running')")
        reopened = Workspace(self.home).model_logs.detail(identifier)
        self.assertEqual((reopened["status"], reopened["error_code"]), ("unknown", "interrupted"))

    def test_no_interference_on_write_failure_and_no_internal_error_text(self):
        with self.assertLogs(level="WARNING") as warnings, patch.object(self.store, "begin",
                side_effect=sqlite3.OperationalError("sensitive-failure")):
            with model_logs.bind(self.ws, source="cycle"), model_logs.attempt(URL, "", BODY) as call:
                call.headers(200)
                call.frame({})
                call.response(ANSWER)
        self.assertNotIn("sensitive-failure", str(warnings.output))
        with self.assertRaisesRegex(RuntimeError, "private-trace"):
            with model_logs.bind(self.ws, source="cycle"), model_logs.attempt(URL, "", BODY):
                raise RuntimeError("private-trace")
        self.assertNotIn("private-trace", str(self.store.list()))

    def test_failure_after_http_200_and_real_connect_endpoint(self):
        client = self.client()
        data = {"url": str(URL), "name": "local", "model": "demo", "allow_local": True, "allow_http": True}
        with patch.object(httpx.HTTPTransport, "handle_request", return_value=httpx.Response(200, json=ANSWER)) as send:
            self.assertEqual(client.post("/local/v1/models", json=data).status_code, 502)
            rows = client.get("/local/v1/model-logs?status=error&source=connect").json()["items"]
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["http_status"], 200)
            self.assertIn("配置未保存", rows[0]["error"])
            self.assertEqual(send.call_count, 1)

    def client(self):
        origin = "http://127.0.0.1:17658"
        app = create_app(self.ws, Path("output/personal/portal"), origin)
        client = self.enterContext(TestClient(app, base_url=origin))
        self.assertEqual(client.get("/local/v1/model-logs").status_code, 403)
        token = client.get("/").text.split('name="personal-session" content="')[1].split('"')[0]
        client.headers.update({"X-Personal-Session": token})
        return client

    def test_local_api_guards_retention_consent_pagination_and_manual_purge(self):
        client = self.client()
        path = "/local/v1/model-logs"
        self.assertEqual(client.get(path, headers={"Origin": "https://example.invalid"}).status_code, 403)
        for settings in [{"detailed": True, "retention_days": 31}, {"detailed": "yes", "retention_days": 5}]:
            self.assertEqual(client.post(path + "/settings", json=settings).status_code, 422)
        settings = {"detailed": True, "retention_days": 1}
        self.assertEqual(client.post(path + "/settings", json=settings).json(), settings)
        first, second = self.emit(), self.emit()
        page = client.get(path + "?limit=1&task_id=task").json()
        self.assertEqual(page["items"][0]["id"], second)
        self.emit()
        tail = client.get(path + "?limit=1&task_id=task&before=" + str(page["next"])).json()
        self.assertEqual(tail["items"][0]["id"], first)
        response = client.get(path + "/" + first)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertEqual(response.json()["request"], BODY)
        self.assertEqual(client.post(path + "/clear", json={"confirm": False}).status_code, 409)
        self.assertEqual(client.post(path + "/clear", json={"confirm": True}).json(), {"deleted": 3})
        self.assertEqual(client.get(path + "/" + first).status_code, 404)
