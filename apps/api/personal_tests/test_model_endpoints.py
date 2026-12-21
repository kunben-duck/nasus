"""Offline model connection checks using the actual request builder."""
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
