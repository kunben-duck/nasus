"""Python 3.12 personal runtime regressions, independent of the team pytest environment."""
import json
import socket
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Event
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from apps.api.app.personal import provider
from apps.api.app.personal.api import create_app
from apps.api.app.personal.design import Case, Design, Review
from apps.api.app.personal.launcher import backup_database
from apps.api.app.personal.storage import Conflict, Workspace
from apps.api.app.personal.workflow import Action, Start, Workflow

CASE = {"title": "修改标题", "precondition": "已打开文章", "steps": [
    {"action": "填写新标题并保存", "expected": "刷新后显示新标题"},
]}
DESIGN = {"points": [{"title": "保存后回读", "criteria": [1], "cases": [CASE]}]}
REVIEW = {"criteria": ["刷新后显示新标题"], "questions": []}
MODEL = "https://example.com/v1"


def reply(body):
    return provider.Reply(json.dumps(body), {"total_tokens": 10}, "external")


def sse_chunk(delta, finish=None):
    chunk = {"choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
    return "data: " + json.dumps(chunk, ensure_ascii=False) + "\r\n\r\n"


class ModelApiTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.workspace = Workspace(self.home)
        origin = "http://127.0.0.1:17658"
        app = create_app(self.workspace, Path("output/personal/portal"), origin)
        self.client = self.enterContext(TestClient(app, base_url=origin))
        token = self.client.get("/").text.split('name="personal-session" content="')[1].split('"')[0]
        self.client.headers.update({"X-Personal-Session": token})
        self.model = dict(name="内网模型", model="chat", url="https://gateway.invalid:8443/v1", api_key="test-secret")
        self.dns = self.enterContext(patch.object(socket, "getaddrinfo", return_value=[
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.1.2.3", 8443))]))
        self.send = self.enterContext(patch.object(httpx.HTTPTransport, "handle_request"))
        self.save = self.enterContext(patch.object(provider, "save_key"))

    def test_project_can_be_created_before_saving_any_resource(self):
        def create(name):
            return self.client.post("/local/v1/projects", json={"name": name})

        self.assertEqual(create("  ").status_code, 409)
        self.assertEqual(create("名" * 81).status_code, 422)
        project = create("  订单 / 支付  ").json()
        self.assertEqual(project["name"], "订单 / 支付")
        self.assertEqual(create("订单 / 支付").json(), project)
        self.assertEqual(self.workspace.overview()["projects"], [project])
        self.assertFalse(self.workspace.overview()["tasks"])
        self.send.assert_not_called()

    def test_add_intranet_gateway_and_reopen(self):
        self.send.return_value = httpx.Response(200, json={"choices": [{"message": {"content": '{"ok":true}'}}]})
        result = self.client.post("/local/v1/models", json=self.model)
        self.assertEqual(result.status_code, 201)
        self.send.assert_called_once()
        self.save.assert_called_once_with(result.json()["id"], "test-secret")
        overview = Workspace(self.home).overview()
        self.assertEqual(overview["models"][0]["url"], self.model["url"])
        self.assertEqual(overview["models"][0]["active"], 1)
        self.assertNotIn("test-secret", result.text + str(overview))

    def test_http_requires_confirmation_before_connecting_and_keeps_the_saved_scheme(self):
        model = self.model | {"url": "http://gateway.invalid/v1"}
        for flags in ({}, {"allow_http": False}, {"allow_http": "true"}):
            response = self.client.post("/local/v1/models", json=model | flags)
            self.assertEqual(response.status_code, 422)
            self.assertNotIn("test-secret", response.text)
            if not flags:
                self.assertIn("明文", response.json()["message"])
        self.dns.assert_not_called()
        self.send.assert_not_called()
        self.save.assert_not_called()
        self.assertEqual(self.workspace.overview()["models"], [])

        self.dns.return_value = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.1.2.3", 80))]
        self.send.return_value = httpx.Response(200, json={"choices": [{"message": {"content": '{"ok":true}'}}]})
        result = self.client.post("/local/v1/models", json=model | {"allow_http": True})
        self.assertEqual(result.status_code, 201)
        self.save.assert_called_once_with(result.json()["id"], "test-secret")
        self.send.assert_called_once()
        request = self.send.call_args.args[-1]
        self.assertEqual(str(request.url), "http://10.1.2.3/v1/chat/completions")
        self.assertEqual(request.headers["host"], "gateway.invalid")
        saved = Workspace(self.home).overview()["models"][0]
        self.assertEqual(saved["url"], model["url"])
        self.assertNotIn("allow_http", saved)
        self.assertNotIn("test-secret", str(saved))

    def test_invalid_fields_are_identified_without_reflecting_input(self):
        for changes, expected in (
            ({"name": " "}, "显示名称"), ({"model": "a" * 161}, "模型名称"),
            ({"api_key": "test-secret" * 210}, "API Key"), ({"url": "https://example.com/" + "a" * 500}, "500"),
            ({"url": "ftp://gateway.invalid/v1"}, "HTTPS"),
            ({"url": "https://gateway.invalid/v1?key=test-secret"}, "查询参数"),
            ({"url": "https://127.0.0.1/v1"}, "回环"), ({"test-secret": "x"}, "格式"),
        ):
            with self.subTest(field=expected):
                response = self.client.post("/local/v1/models", json=self.model | changes)
                self.assertEqual(response.status_code, 422)
                self.assertIn(expected, response.json()["message"])
                self.assertNotIn("test-secret", response.text)
        self.dns.assert_not_called()
        self.send.assert_not_called()
        self.save.assert_not_called()

    def test_unexpected_gateway_page_returns_safe_diagnosis_without_saving(self):
        self.send.return_value = httpx.Response(200, text="<html>test-secret</html>")
        result = self.client.post("/local/v1/models", json=self.model)
        self.assertEqual(result.status_code, 502)
        self.assertIn("HTTP 200", result.json()["message"])
        self.assertIn("HTML", result.json()["message"])
        self.assertNotIn("test-secret", result.text)
        self.send.assert_called_once()
        self.save.assert_not_called()
        self.assertEqual(self.workspace.overview()["models"], [])

    def test_add_http_model_when_gateway_streams_despite_stream_false(self):
        self.dns.return_value = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.1.2.3", 80))]
        model = self.model | {"url": "http://gateway.invalid/v1", "allow_http": True}
        raw = (": ping\r\n\r\n" + sse_chunk({"role": "assistant"})
               + sse_chunk({"content": '{"note":"中文","ok":tr'})
               + sse_chunk({"content": "ue}"}) + sse_chunk({}, "stop") + "data: [DONE]\r\n\r\n").encode()
        split = raw.index("中".encode()) + 1
        self.send.return_value = httpx.Response(
            200, headers={"Content-Type": "text/event-stream; charset=utf-8"}, content=iter([raw[:split], raw[split:]]))
        result = self.client.post("/local/v1/models", json=model)
        self.assertEqual(result.status_code, 201)
        self.send.assert_called_once()
        self.assertIs(json.loads(self.send.call_args.args[0].content)["stream"], False)
        self.save.assert_called_once_with(result.json()["id"], "test-secret")
        saved = Workspace(self.home).overview()["models"]
        self.assertEqual([item["id"] for item in saved], [result.json()["id"]])
        self.assertNotIn("test-secret", result.text + str(saved))

    def test_invalid_sse_never_saves_or_retries_even_after_receiving_valid_content(self):
        valid = sse_chunk({"content": '{"ok":true}'})
        done = sse_chunk({}, "stop") + "data: [DONE]\n\n"
        for label, stream in (
            ("malformed", valid + "data: private-marker\n\n" + done),
            ("error", valid + 'event: error\ndata: {"error":{"message":"private-marker"}}\n\n' + done),
            ("early EOF", valid),
            ("content filter", valid + sse_chunk({}, "content_filter") + "data: [DONE]\n\n"),
            ("length", valid + sse_chunk({}, "length") + "data: [DONE]\n\n"),
            ("wrong ok type", sse_chunk({"content": '{"ok":"true"}'}) + done),
        ):
            with self.subTest(label=label):
                self.send.reset_mock()
                self.send.return_value = httpx.Response(200, headers={"Content-Type": "text/event-stream"}, text=stream)
                result = self.client.post("/local/v1/models", json=self.model)
                self.assertEqual(result.status_code, 502)
                if label == "wrong ok type":
                    self.assertIn("模型没有按要求返回 JSON", result.json()["message"])
                self.assertNotIn("private-marker", result.text)
                self.assertNotIn("test-secret", result.text)
                self.send.assert_called_once()
                self.save.assert_not_called()
                self.assertEqual(self.workspace.overview()["models"], [])


class PersonalTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.workspace = Workspace(self.home)
        self.flow = Workflow(self.workspace)
        self.start = Start(project="本地项目", requirement="支持修改文章", model_id="tested")
        with self.workspace.transaction(write=True) as db:
            db.execute("INSERT INTO models VALUES('tested','测试',?,'external',1,'now')", (MODEL,))
        keys = patch.object(provider, "read_key", return_value="test-placeholder")
        self.keys = keys.start()
        self.addCleanup(keys.stop)
        request = patch.object(provider, "request", side_effect=AssertionError("unexpected model request"))
        self.request = request.start()
        self.addCleanup(request.stop)

    def drain(self):
        for _ in range(12):
            if not self.flow.process_next():
                return
        self.fail("queue did not drain")

    def test_clarification_generation_edit_confirmation_and_restart(self):
        self.request.side_effect = [reply({"criteria": [], "questions": ["成功后如何展示？"]}),
                                    reply(REVIEW), reply(DESIGN)]
        first = self.flow.dispatch("initial", self.start)
        self.assertEqual(first, self.flow.dispatch("initial", self.start))
        with self.assertRaises(Conflict):
            self.flow.dispatch("initial", Start(project="other", requirement="other"))
        identifier = first["id"]
        self.drain()
        waiting = Workspace(self.home).detail(identifier)
        self.assertEqual(waiting["status"], "waiting")
        self.assertEqual(waiting["dialogue"][0]["questions"], ["成功后如何展示？"])
        answer = Action(action="answer", revision=waiting["revision"], answer="刷新后显示新标题", model_id="tested")
        self.flow.dispatch("answer", answer, identifier)
        self.drain()
        result = self.workspace.detail(identifier)
        self.assertEqual(result["status"], "ready")
        self.assertEqual(len(result["jobs"]), 3)
        self.assertEqual(result["dialogue"][0]["answer"], answer.answer)
        self.assertEqual(self.request.call_count, 3)
        self.keys.assert_called_once_with("tested")
        item = result["points"][0]["cases"][0]
        content = Case(**{**CASE, "title": "编辑版"})
        self.workspace.edit_case(identifier, item["id"], 1, content, False)
        with self.assertRaises(Conflict):
            self.workspace.edit_case(identifier, item["id"], 1, content, True)
        other = self.flow.dispatch("second", Start(project="another", requirement="other"))
        with self.assertRaises(Conflict):
            self.workspace.edit_case(other["id"], item["id"], 2, content, True)
        self.workspace.edit_case(identifier, item["id"], 2, content, True)
        saved = Workspace(self.home).detail(identifier)
        self.assertEqual(saved["status"], "confirmed")
        history = saved["points"][0]["cases"][0]["versions"]
        self.assertEqual([v["title"] for v in history], ["修改标题", "编辑版", "编辑版"])
        self.assertEqual([v["confirmed"] for v in history], [False, False, True])
        self.workspace.edit_case(identifier, item["id"], 3, content, False)
        self.assertEqual(self.workspace.detail(identifier)["status"], "ready")

    def test_original_reply_survives_restart_without_resending(self):
        self.request.side_effect = [reply({"questions": ["请澄清"], "criteria": []})]
        identifier = self.flow.dispatch("initial", self.start)["id"]
        self.flow.process_next()
        self.assertEqual(self.workspace.detail(identifier)["jobs"][0]["state"], "received")
        self.flow = Workflow(Workspace(self.home))
        self.drain()
        self.assertEqual(self.workspace.detail(identifier)["status"], "waiting")
        self.request.assert_called_once()

    def test_uncertain_requests_do_not_restart(self):
        identifier = self.flow.dispatch("initial", self.start)["id"]
        with self.workspace.transaction(write=True) as db:
            db.execute("UPDATE jobs SET state='sending'")
        self.flow.start()
        self.flow.close()
        self.assertEqual(self.workspace.detail(identifier)["status"], "unknown")
        self.request.assert_not_called()

    def test_cancel_before_credential_access_does_not_send(self):
        identifier = self.flow.dispatch("initial", self.start)["id"]

        def unlock(reference):
            current = self.workspace.detail(identifier)
            self.assertEqual(current["status"], "unlocking")
            self.assertEqual(current["jobs"][0]["state"], "queued")
            self.flow.dispatch("cancel", Action(action="cancel", revision=current["revision"]), identifier)
            return "test-placeholder"

        self.keys.side_effect = unlock
        self.drain()
        self.assertEqual(self.workspace.detail(identifier)["status"], "cancelled")
        self.request.assert_not_called()

    def test_parallel_key_reads_share_one_prompt_without_blocking_other_models(self):
        entered, release = Event(), Event()

        def unlock(reference):
            if reference == "tested":
                entered.set()
                self.assertTrue(release.wait(5))
            return "fake-" + reference

        self.keys.side_effect = unlock
        with ThreadPoolExecutor(max_workers=5) as pool:
            reads = [pool.submit(self.workspace.model_keys.get, "tested") for _ in range(4)]
            try:
                self.assertTrue(entered.wait(3))
                other = pool.submit(self.workspace.model_keys.get, "other")
                self.assertEqual(other.result(3), "fake-other")
            finally:
                release.set()
            self.assertEqual([r.result() for r in reads], ["fake-tested"] * 4)
        self.assertEqual(self.keys.call_count, 2)

    def test_denial_does_not_poison_retry_and_workspace_shutdown_drops_key(self):
        self.keys.side_effect = [provider.ModelError("denied"), "first", "second"]
        url = "http://127.0.0.1:17658"
        with TestClient(create_app(self.workspace, Path("output/personal/portal"), url), base_url=url):
            self.keys.assert_not_called()
            with self.assertRaises(provider.ModelError):
                self.workspace.model_keys.get("tested")
            self.assertFalse(self.workspace.model_keys.loaded("tested"))
            self.assertEqual(self.workspace.model_keys.get("tested"), "first")
            self.assertEqual(self.workspace.model_keys.get("tested"), "first")
        self.assertFalse(self.workspace.model_keys.loaded("tested"))
        self.assertEqual(Workspace(self.home).model_keys.get("tested"), "second")
        self.assertEqual(self.keys.call_count, 3)

    def test_cancel_during_call_does_not_publish_late_results(self):
        identifier = self.flow.dispatch("initial", self.start)["id"]

        def cancel(*args):
            revision = self.workspace.detail(identifier)["revision"]
            self.flow.dispatch("stop", Action(action="cancel", revision=revision), identifier)
            return reply({"questions": ["忽略"], "criteria": []})

        self.request.side_effect = cancel
        self.drain()
        detail = self.workspace.detail(identifier)
        self.assertEqual((detail["status"], detail["dialogue"]), ("cancelled", []))
        self.request.assert_called_once()

    def test_hallucinated_or_incomplete_conditions_are_not_accepted(self):
        with self.assertRaises(ValueError):
            Review(criteria=["不记录历史"], questions=[]).verify_sources(
                {"requirement": "不涉及历史", "clarifications": []})
        with self.assertRaises(ValueError):
            Design(**DESIGN).validate_coverage(2)
        self.request.side_effect = [reply(REVIEW)]
        identifier = self.flow.dispatch("initial", self.start)["id"]
        self.drain()
        result = self.workspace.detail(identifier)
        self.assertEqual((result["status"], result["points"]), ("failed", []))

    def test_invalid_endpoints_and_keyring_failure(self):
        for url in ("ftp://example.org", "https://127.0.0.2", "https://0.0.0.0", "https://[::]",
                    "https://u:p@example.org", "https://example.org?key=value"):
            with self.assertRaises(ValueError):
                provider.ModelConfig(name="test", model="test", url=url)
        config = provider.Connection(name="test", model="test", url=MODEL, api_key="test-secret")
        self.request.side_effect = [reply({"ok": False}), reply({"ok": True})]
        with patch.object(provider, "save_key", side_effect=provider.ModelError("unavailable")) as save:
            with self.assertRaises(provider.ModelError):
                self.workspace.add_model(config)
            save.assert_not_called()
            with self.assertRaises(provider.ModelError):
                self.workspace.add_model(config)
        self.assertEqual(len(self.workspace.overview()["models"]), 1)
        self.assertFalse(self.workspace.model_keys.loaded(save.call_args.args[0]))

    def test_backup_is_readable_while_the_application_is_running(self):
        created = self.flow.dispatch("draft", Start(project="测试", requirement="备份测试"))
        backup = backup_database(self.workspace, self.home)
        with closing(sqlite3.connect(backup)) as copy:
            self.assertEqual(copy.execute("PRAGMA integrity_check").fetchone(), ("ok",))
            row = copy.execute("SELECT requirement FROM designs WHERE id=?", (created["id"],)).fetchone()
            self.assertEqual(row, ("备份测试",))

    def test_unknown_response_requires_deliberate_retry(self):
        self.request.side_effect = [
            provider.ModelError("结果未知", unknown=True),
            reply({"criteria": [], "questions": ["需要什么结果？"]}),
        ]
        identifier = self.flow.dispatch("create", self.start)["id"]
        self.drain()
        result = self.workspace.detail(identifier)
        self.assertEqual(result["status"], "unknown")
        self.request.assert_called_once()
        action = Action(action="retry", revision=result["revision"], model_id="tested")
        self.flow.dispatch("retry", action, identifier)
        self.drain()
        self.assertEqual(self.request.call_count, 2)
        self.assertEqual(self.workspace.detail(identifier)["status"], "waiting")

    def test_invalid_model_selection_rolls_back_project_and_requirement(self):
        with self.assertRaises(Conflict):
            self.flow.dispatch("invalid", Start(project="测试", requirement="范围", model_id="missing"))
        overview = self.workspace.overview()
        self.assertFalse(overview["projects"])
        self.assertFalse(overview["designs"])

    def test_offline_http_draft_and_origin_checks(self):
        portal = Path("output/personal/portal")
        url = "http://127.0.0.1:17658"
        fresh = Workspace(self.home / "empty")
        with TestClient(create_app(fresh, portal, url), base_url=url) as client:
            home = client.get("/")
            session = home.text.split('name="personal-session" content="')[1].split('"')[0]
            self.assertEqual(client.get("/local/v1/workspace").status_code, 403)
            client.headers.update({"x-personal-session": session, "Idempotency-Key": "offline-test"})
            self.assertEqual(client.get("/local/v1/workspace", headers={"Origin": "https://example.org"}).status_code, 403)
            self.assertEqual(client.get("/local/v1/workspace").json()["models"], [])
            error = client.post("/local/v1/models", json={"url": "bad", "api_key": "test-secret"})
            self.assertEqual(error.status_code, 422)
            self.assertNotIn("test-secret", error.text)
            draft = {"requirement": "保存未联网需求", "project": "空白项目"}
            created = client.post("/local/v1/designs", json=draft)
            self.assertEqual(created.status_code, 202)
            self.assertEqual(client.post("/local/v1/designs", json={**draft, "model_id":"any"}).status_code, 409)
            retired = client.post("/local/v1/designs/" + created.json()["id"] + "/actions",
                                  json={"action":"answer", "answer":"你能做什么", "revision":1})
            self.assertEqual(retired.status_code, 409)
            self.assertEqual(len(client.get("/local/v1/workspace").json()["designs"]), 1)
            self.assertEqual(client.post("/local/v1/designs", json=draft).json(), created.json())
        detail = Workspace(self.home / "empty").detail(created.json()["id"])
        self.assertEqual((detail["status"], detail["requirement"]), ("draft", draft["requirement"]))
        self.request.assert_not_called()
        self.keys.assert_not_called()
