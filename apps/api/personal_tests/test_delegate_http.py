"""A delegated HTTP step may carry only the explicit same-origin requirement."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from threading import Thread
import unittest

from apps.api.app.personal import cycle_runner
from apps.api.app.personal.delegate_http import plan


def case(*pairs):
    return dict(title="配送接口", precondition="无需登录", steps=[
        dict(action=action, expected=expected) for action, expected in pairs])


class DelegatedHttp(unittest.TestCase):
    def test_get_and_typed_field(self):
        action = "GET /qa/availability?city=Shanghai"
        expected = "返回 HTTP 200，JSON 字段 available 为 true"
        result = plan(case((action, expected)), action + " " + expected + "。")
        self.assertEqual(result, [dict(method="GET", path="/qa/availability?city=Shanghai", body=None,
                                       status=200, field="available", expected=True)])
        self.assertIs(result[0]["expected"], True)
        for value in ('"已送达"', '["A", "B"]', "null", "false", "0", "3.5"):
            with self.subTest(value=value):
                expected = "HTTP 200，data.items.0.result = " + value
                result = plan(case((action, expected)), action + " 应返回 " + expected)
                self.assertEqual(result[0]["field"], "data.items.0.result")
                self.assertIs(type(result[0]["expected"]), type(json.loads(value)))
                self.assertEqual(result[0]["expected"], json.loads(value))

    def test_only_wholly_ui_cases_return_none(self):
        ui = ("点击“查询”按钮", "页面显示“可配送”")
        self.assertIsNone(plan(case(ui), "点击“查询”按钮后，页面显示“可配送”"))
        source = "GET /items 返回 HTTP 200"
        with self.assertRaises(ValueError):
            plan(case(ui), source)
        with self.assertRaises(ValueError):
            plan(case(("GET /items", "HTTP 200"), ui), source + "；点击“查询”按钮后，页面显示“可配送”")

    def test_wrong_or_omitted_assertions_and_invented_requests(self):
        example = "GET /items/1?size=1 返回 HTTP 200，data.ok = true"
        for action, expected in (
            ("GET /items/1?size=1", "HTTP 200"),
            ("GET /items/1?size=1", "HTTP 200，data.ok = 1"),
            ("GET /items/1?size=1", "HTTP 200，data.other = true"),
            ("GET /items/1?size=1", "HTTP 200，data.ok = true 且 data.other = false"),
            ("GET /items/1?size=1", "HTTP 201，data.ok = true"),
            ("GET /items/1?size=2", "HTTP 200，data.ok = true"),
            ("GET /items/1", "HTTP 200，data.ok = true"),
            ("POST /items/1?size=1 {}", "HTTP 200，data.ok = true"),
        ):
            with self.subTest(action=action, expected=expected), self.assertRaises(ValueError):
                plan(case((action, expected)), example, allow_writes=True)
        for source in ("禁止请求 " + example, example + "，且 data.other = 100", example + "；" + example):
            with self.subTest(source=source), self.assertRaises(ValueError):
                plan(case(("GET /items/1?size=1", "HTTP 200，data.ok = true")), source)

    def test_source_cannot_slice_off_a_prohibition_or_an_additional_assertion(self):
        action, expected = "GET /orders/7", "HTTP 200，items.0.count = 1"
        content = case((action, expected))
        source = action + " 返回 " + expected
        self.assertEqual(plan(content, source, requirement="查询订单：" + source + "。\n第二条。")[0]["expected"], 1)
        for requirement in ("禁止调用 " + source, "Do not send " + source, "只需要检查页面显示结果",
                            "页面仅展示文案：" + source, "禁止以下操作：\n" + source,
                            source + "，并且 items.0.enabled = true", source + "0", source + ".5"):
            with self.subTest(requirement=requirement), self.assertRaises(ValueError):
                plan(content, source, requirement=requirement)

    def test_no_credentials_origins_substitutions_or_ambiguous_payloads(self):
        for action in ("GET //other.example/items", "GET https://other.example/items", "GET /api/../items",
                       "GET /items?token=test", "GET /items/:id", "GET /items/{id}", "GET /items {}",
                       "POST /items", "DELETE /items/1", 'POST /items {"count":1,"count":2}',
                       'POST /items {"name":"ok","apiKey":"example"}', 'PUT /items {"count":NaN}',
                       "POST /items {} 再发 GET /other"):
            with self.subTest(action=action), self.assertRaises(ValueError):
                plan(case((action, "HTTP 200")), action + " HTTP 200", allow_writes=True)
        for expected in ("返回成功", "HTTP 503", "HTTP 200，token = 3", "HTTP 200，data.total > 1"):
            with self.subTest(expected=expected), self.assertRaises(ValueError):
                plan(case(("GET /items", expected)), "GET /items " + expected)

    def test_approved_write_uses_the_original_payload(self):
        for method in ("POST", "PATCH", "PUT"):
            source = method + ' /items，JSON 请求体 {"id":1,"city":"上海"}，返回 HTTP 201'
            action = method + ' /items {"city":"上海","id":1}'
            content = case((action, "HTTP 201"))
            with self.subTest(method=method):
                with self.assertRaisesRegex(ValueError, "未授权"):
                    plan(content, source)
                with self.assertRaises(ValueError):
                    plan(case((action.replace("1", "true"), "HTTP 201")), source, allow_writes=True)
                self.assertEqual(plan(content, source, allow_writes=True)[0]["body"], {"id": 1, "city": "上海"})

    def test_real_loopback_write_then_read_once_in_order(self):
        calls = []

        class Fixture(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                calls.append((self.command, self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
                self.send_response(201)
                self.end_headers()

            def do_GET(self):
                calls.append((self.command, self.path))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(calls[0][2]).encode())

        server = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), Fixture))
        Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
        self.addCleanup(server.shutdown)
        create = ('POST /items，JSON 请求体 {"city":"上海"}', "HTTP 201")
        read = ("GET /items/1", 'HTTP 200，city = "上海"')
        source = "；".join(" 返回 ".join(row) for row in (create, read))
        steps = plan(case(create, read), source, allow_writes=True)
        with self.assertRaises(ValueError):
            plan(case(read, create), source, allow_writes=True)
        self.assertEqual(calls, [])
        progress = []
        result = cycle_runner.execute(f"http://127.0.0.1:{server.server_port}",
                                      dict(case_id="sample", steps=steps), progress.append)
        self.assertEqual(result["status"], "passed")
        self.assertEqual(calls, [("POST", "/items", {"city": "上海"}), ("GET", "/items/1")])
        self.assertEqual(result["steps"], progress)
