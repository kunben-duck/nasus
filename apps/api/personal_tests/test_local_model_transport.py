"""Personal model configuration and direct connections to disposable loopback servers."""
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
import socket
from threading import Thread
import unittest
from unittest.mock import patch

import httpx
from pydantic import ValidationError

from apps.api.app.personal import provider


LOCAL = "http://127.0.0.1:60091/v1"
REPLY = {"choices": [{"message": {"role": "assistant", "content": '{"ok":true}'}, "finish_reason": "stop"}]}


def connection(url=LOCAL, **fields):
    return provider.Connection(name="本地测试", model="chat", url=url, **fields)


class LocalModelTransport(unittest.TestCase):
    def test_only_confirmed_local_endpoints_allow_a_blank_key(self):
        for authority in ("127.0.0.1", "localhost", "LOCALHOST", "[::1]", "[0:0:0:0:0:0:0:1]"):
            for scheme in ("http", "https"):
                address = f"{scheme}://{authority}:60091/v1/"
                with self.subTest(url=address):
                    with self.assertRaises(ValidationError) as error:
                        connection(address, allow_http=True, api_key="test-key")
                    self.assertEqual(error.exception.errors()[0]["type"], "local_consent")
                    if scheme == "http":
                        with self.assertRaises(ValidationError) as error:
                            connection(address, allow_local=True)
                        self.assertEqual(error.exception.errors()[0]["type"], "http_consent")
                    config = connection(address, allow_http=scheme == "http", allow_local=True)
                    self.assertTrue(config.is_local)
                    self.assertEqual(config.api_key.get_secret_value(), "")
                    self.assertNotIn("allow_local", config.model_dump())
                    self.assertEqual(config.chat_url().port, 60091)
                    self.assertEqual(config.chat_url().path, "/v1/chat/completions")
        for flag in ("true", 1, False):
            with self.assertRaises(ValidationError):
                connection(allow_local=flag, allow_http=True)

    def test_external_and_special_addresses_never_inherit_local_permissions(self):
        for host in ("localhost.", "127.0.0.1.", "127.0.0.2", "127.1", "0.0.0.0", "[::]", "[::1%1]",
                     "[::ffff:127.0.0.1]", "169.254.1.2", "[fe80::1]", "localhost.example", "10.0.0.1",
                     "localhost@gateway.invalid", "127.0.0.1:0", "127.0.0.1:65536", "localhost:"):
            with self.subTest(host=host), self.assertRaises(ValidationError):
                connection(f"http://{host}/v1", allow_http=True, allow_local=True, api_key="test-key")
        for fields in ({}, {"api_key": ""}, {"api_key": "  "}):
            with self.assertRaises(ValidationError) as error:
                connection("https://gateway.invalid/v1", **fields)
            self.assertEqual(error.exception.errors()[0]["type"], "model_key_required")
        with patch.object(socket, "getaddrinfo") as dns, patch.object(httpx.HTTPTransport, "handle_request") as send:
            with self.assertRaisesRegex(provider.ModelError, "API Key"):
                provider.post_chat(httpx.URL("https://gateway.invalid/v1/chat/completions"), " ", {})
            dns.assert_not_called()
            send.assert_not_called()

    def test_explicit_localhost_keeps_host_and_tls_identity_when_ipv4_is_unavailable(self):
        config = connection("https://LOCALHOST:60091/v1/chat/completions", allow_local=True)
        with patch.object(socket, "getaddrinfo") as dns, patch.object(httpx.HTTPTransport, "handle_request",
                side_effect=[httpx.ConnectError("refused"), httpx.Response(200, json=REPLY)]) as send:
            provider.test_connection(config, "")
        dns.assert_not_called()
        first, second = (call.args[0] for call in send.call_args_list)
        self.assertEqual((first.url.host, second.url.host), ("127.0.0.1", "::1"))
        self.assertEqual(first.content, second.content)
        for request in (first, second):
            self.assertEqual(request.url.path, "/v1/chat/completions")
            self.assertEqual(request.headers["host"], "localhost:60091")
            self.assertEqual(request.extensions["sni_hostname"], "localhost")
            self.assertNotIn("authorization", request.headers)

    def test_ambiguous_request_or_redirect_never_changes_the_address_family(self):
        config = connection("http://localhost:60091/v1", allow_local=True, allow_http=True)
        for error in (httpx.ReadTimeout("wait"), httpx.WriteError("interrupted"), httpx.Response(200, text="bad"),
                      httpx.Response(307, headers={"Location": "https://other.invalid/"})):
            with self.subTest(error=error), patch.object(httpx.HTTPTransport, "handle_request",
                                                         side_effect=[error]) as send:
                with self.assertRaises(provider.ModelError):
                    provider.test_connection(config, "")
                send.assert_called_once()

    def test_ipv4_direct_with_and_without_key(self):
        self.check_server(socket.AF_INET, "127.0.0.1", "127.0.0.1")

    @unittest.skipUnless(socket.has_ipv6, "IPv6 not supported")
    def test_ipv6_direct_with_and_without_key(self):
        self.check_server(socket.AF_INET6, "::1", "[::1]")

    def check_server(self, family, address, literal):
        received = []

        class Server(HTTPServer):
            address_family = family

        class Endpoint(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                received.append((self.headers["Host"], self.path, self.headers.get("Authorization"), body["model"]))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(REPLY).encode())

        server = self.enterContext(Server((address, 0), Endpoint))
        port = server.server_port
        if family == socket.AF_INET6:
            # Hold the IPv4 port closed so localhost can only connect to this fixture.
            self.enterContext(socket.socket(socket.AF_INET, socket.SOCK_STREAM)).bind(("127.0.0.1", port))
        worker = Thread(target=server.serve_forever, args=(0.03,), daemon=True)
        worker.start()
        self.addCleanup(worker.join, 2)
        self.addCleanup(server.shutdown)
        proxy = "http://127.0.0.1:1"
        with patch.dict(os.environ, HTTP_PROXY=proxy, ALL_PROXY=proxy, http_proxy=proxy, NO_PROXY="", no_proxy=""):
            for host, key in ((literal, " "), ("localhost", "test-key")):
                config = connection(f"http://{host}:{port}/v1", allow_http=True, allow_local=True, api_key=key)
                provider.test_connection(config, config.api_key.get_secret_value())
        self.assertEqual(received, [(f"{literal}:{port}", "/v1/chat/completions", None, "chat"),
                                    (f"localhost:{port}", "/v1/chat/completions", "Bearer test-key", "chat")])
