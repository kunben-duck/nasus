"""Offline model connection checks using the actual request builder."""
import json
import socket
import unittest
from unittest.mock import patch

import httpx

from apps.api.app.personal import provider


def address(ip, port=443):
    if ":" in ip:
        return socket.AF_INET6, socket.SOCK_STREAM, 6, "", (ip, port, 0, 0)
    return socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port)


class ModelEndpointTests(unittest.TestCase):
    def setUp(self):
        self.dns = self.enterContext(patch.object(socket, "getaddrinfo"))
        self.send = self.enterContext(patch.object(httpx.HTTPTransport, "handle_request"))

    def test_connection_preserves_scheme_port_path_and_gateway_identity(self):
        for url, ip in (
            ("http://gateway.invalid/v1", "10.1.2.3"),
            ("http://gateway.invalid:8080/v1/chat/completions/", "172.16.1.2"),
            ("https://gateway.invalid:8443/v1/", "10.1.2.3"),
            ("https://public.invalid/v1/chat/completions", "8.8.8.8"),
            ("https://192.168.1.10/v1", "192.168.1.10"),
            ("https://[fd00::10]/v1/chat/completions/", "fd00::10"),
        ):
            with self.subTest(url=url):
                endpoint = httpx.URL(url)
                port = endpoint.port or (80 if endpoint.scheme == "http" else 443)
                self.dns.reset_mock()
                self.dns.return_value = [address(ip, port)]
                self.send.reset_mock()
                self.send.return_value = httpx.Response(200, json={
                    "choices": [{"message": {"content": '{"ok":true}'}}],
                })
                config = provider.ModelConfig(name="test", model="chat", url=url)
                provider.test_connection(config, "placeholder")
                self.dns.assert_called_once_with(endpoint.host, port, type=socket.SOCK_STREAM)
                self.send.assert_called_once()
                request = self.send.call_args.args[-1]
                self.assertEqual(request.url.scheme, endpoint.scheme)
                self.assertEqual(request.url.host, ip)
                self.assertEqual(request.url.port, endpoint.port)
                self.assertEqual(request.url.path, "/v1/chat/completions")
                self.assertEqual(request.headers["host"], endpoint.netloc.decode("ascii"))
                self.assertEqual(request.headers["accept"], "application/json")
                data = json.loads(request.content)
                self.assertIs(data["stream"], False)
                self.assertTrue({"max_tokens", "max_completion_tokens", "max_output_tokens"}.isdisjoint(data))
                if endpoint.scheme == "https":
                    self.assertEqual(request.extensions["sni_hostname"], endpoint.host)
                else:
                    self.assertNotIn("sni_hostname", request.extensions)

    def test_local_endpoints_rejected_even_among_valid_dns_results(self):
        for scheme, port in (("https", 443), ("http", 80)):
            config = provider.ModelConfig(name="test", model="chat", url=f"{scheme}://gateway.invalid/v1")
            for ip in ("127.0.0.1", "::1", "169.254.1.2", "fe80::1"):
                with self.subTest(scheme=scheme, ip=ip):
                    with self.assertRaises(ValueError):
                        host = f"[{ip}]" if ":" in ip else ip
                        provider.ModelConfig(name="test", model="chat", url=f"{scheme}://{host}/v1")
                    self.dns.return_value = [address("10.1.2.3", port), address(ip, port)]
                    with self.assertRaises(provider.ModelError):
                        provider.test_connection(config, "placeholder")
                    self.send.assert_not_called()

    def test_gateway_redirect_is_not_followed(self):
        for scheme, port in (("https", 443), ("http", 80)):
            with self.subTest(scheme=scheme):
                self.dns.return_value = [address("172.16.1.2", port)]
                self.send.reset_mock()
                self.send.return_value = httpx.Response(307, headers={"Location": "https://other.invalid"})
                config = provider.ModelConfig(name="test", model="chat", url=f"{scheme}://gateway.invalid/v1")
                with self.assertRaisesRegex(provider.ModelError, "307"):
                    provider.test_connection(config, "placeholder")
                self.send.assert_called_once()

    def test_ambiguous_response_keeps_the_cause_but_never_leaks_or_retries(self):
        self.dns.return_value = [address("10.1.2.3", 80)]
        config = provider.ModelConfig(name="test", model="chat", url="http://gateway.invalid/v1")
        private = "private-marker"
        for fault, label in (
            (httpx.Response(200, content=b" "), "正文为空"),
            (httpx.Response(200, text="<html>" + private), "HTML"),
            (httpx.Response(200, text="data: " + private), "SSE"),
            (httpx.Response(200, text=private, headers={"content-type": "text/event-stream"}), "SSE"),
            (httpx.Response(200, text=private, headers={"content-type": "text/html; charset=utf-8"}), "HTML"),
            (httpx.Response(200, text=private, headers={"content-type": private}), "无法解析为 JSON"),
            (httpx.ReadTimeout(private), "等待模型响应头超时"),
            (httpx.RemoteProtocolError(private), "协议异常"),
            (httpx.ReadError(private), "连接中断"),
            (httpx.WriteTimeout(private), "发送请求超时"),
            (httpx.WriteError(private), "发送请求时连接中断"),
            (httpx.DecodingError(private), "解码"),
        ):
            with self.subTest(label=label):
                self.send.reset_mock()
                self.send.side_effect = [fault]
                with self.assertRaises(provider.ModelError) as error:
                    provider.test_connection(config, private)
                self.assertTrue(error.exception.unknown)
                self.assertIn(label, str(error.exception))
                self.assertNotIn(private, str(error.exception))
                self.send.assert_called_once()

    def test_read_timeout_after_headers_and_mislabeled_valid_json(self):
        self.dns.return_value = [address("10.1.2.3")]
        config = provider.ModelConfig(name="test", model="chat", url="https://gateway.invalid/v1")
        response = httpx.Response(200)
        self.send.return_value = response
        with patch.object(response, "iter_bytes", side_effect=httpx.ReadTimeout("private")):
            with self.assertRaisesRegex(provider.ModelError, "读取 HTTP 200 响应正文超时") as error:
                provider.test_connection(config, "placeholder")
        self.assertTrue(error.exception.unknown)
        self.send.assert_called_once()
        self.send.return_value = httpx.Response(200, headers={"content-type": "text/html"}, json={
            "choices": [{"message": {"content": '{"ok":true}'}}],
        })
        provider.test_connection(config, "placeholder")
        self.assertEqual(self.send.call_count, 2)

    def test_mislabeled_sse_stops_at_done_without_waiting_for_http_close(self):
        self.dns.return_value = [address("10.1.2.3")]
        config = provider.ModelConfig(name="test", model="chat", url="https://gateway.invalid/v1")

        def chunks():
            stream = ('\ufeffevent: message\r\nid: 1\r\ndata: {"choices":\r\n'
                      'data: [{"delta":{"content":"中文"}}]}\r\n\r\ndata: [DONE]\r\n\r\n').encode()
            for byte in stream:
                yield bytes([byte])
            self.fail("read past [DONE]")

        self.send.return_value = httpx.Response(200, headers={"Content-Type": "application/json"}, content=chunks())
        reply = provider.request(config, "placeholder", "test", {})
        self.assertEqual(reply.content, "中文")
        self.send.assert_called_once()
        self.assertTrue(self.send.return_value.is_closed)

    def test_finished_sse_with_usage_without_done_and_json_labeled_as_stream(self):
        self.dns.return_value = [address("10.1.2.3")]
        config = provider.ModelConfig(name="test", model="chat", url="https://gateway.invalid/v1")
        stream = ('data: {"model":"served","choices":[{"delta":{"content":"a"}},'
                  '{"index":1,"delta":{"content":"other"}}]}\n\n'
                  'data: {"choices":[{"delta":{"content":"b"},"finish_reason":"stop"}]}\n\n'
                  'data: {"choices":[],"usage":{"total_tokens":5}}\n\n')
        self.send.return_value = httpx.Response(200, text=stream)
        self.assertEqual(provider.request(config, "placeholder", "test", {}),
                         provider.Reply("ab", {"total_tokens": 5}, "served"))
        self.send.return_value = httpx.Response(200, headers={"Content-Type": "text/event-stream"}, json={
            "choices": [{"message": {"content": '{"ok":true}'}}],
        })
        provider.test_connection(config, "placeholder")
        self.assertEqual(self.send.call_count, 2)

    def test_uncapped_long_completion_and_gateway_truncation(self):
        self.dns.return_value = [address("10.1.2.3")]
        config = provider.ModelConfig(name="test", model="chat", url="https://gateway.invalid/v1")
        content = json.dumps({"steps": ["检查结果"] * 3000}, ensure_ascii=False)
        for finish in ("stop", "length"):
            self.send.return_value = httpx.Response(200, json={
                "choices": [{"message": {"content": content}, "finish_reason": finish}],
                "usage": {"completion_tokens": 12000},
            })
            if finish == "stop":
                reply = provider.request(config, "placeholder", "test", {})
                self.assertEqual(reply.content, content)
                self.assertEqual(reply.usage["completion_tokens"], 12000)
            else:
                with self.assertRaisesRegex(provider.ModelError, "finish_reason=length"):
                    provider.request(config, "placeholder", "test", {})
            self.assertTrue({"max_tokens", "max_completion_tokens", "max_output_tokens"}.isdisjoint(
                json.loads(self.send.call_args.args[0].content)))
        self.assertEqual(self.send.call_count, 2)

    def test_sse_truncation_and_error_are_distinct_from_invalid_json(self):
        self.dns.return_value = [address("10.1.2.3")]
        config = provider.ModelConfig(name="test", model="chat", url="https://gateway.invalid/v1")
        for event, label, unknown in (
            ('{"choices":[{"delta":{"reasoning_content":"private"},"finish_reason":"length"}]}'
             '\n\ndata: [DONE]', "finish_reason=length", False),
            ('{"choices":[{"delta":{"content":"private"}}]}', "提前结束", True),
            ('{"error":{"message":"private"}}', "返回了错误", True),
        ):
            self.send.reset_mock()
            self.send.return_value = httpx.Response(200, text="data: " + event + "\n\n")
            with self.assertRaisesRegex(provider.ModelError, label) as error:
                provider.test_connection(config, "placeholder")
            self.assertEqual(error.exception.unknown, unknown)
            self.assertNotIn("private", str(error.exception))
            self.send.assert_called_once()
