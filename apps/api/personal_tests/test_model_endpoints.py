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

    def test_connection_uses_resolved_ip_and_original_https_identity(self):
        for url, ip in (
            ("https://gateway.invalid:8443/v1/", "10.1.2.3"),
            ("https://public.invalid/v1/chat/completions", "8.8.8.8"),
            ("https://192.168.1.10/v1", "192.168.1.10"),
            ("https://[fd00::10]/v1/chat/completions/", "fd00::10"),
        ):
            with self.subTest(url=url):
                endpoint = httpx.URL(url)
                self.dns.return_value = [address(ip, endpoint.port or 443)]
                self.send.reset_mock()
                self.send.return_value = httpx.Response(200, json={
                    "choices": [{"message": {"content": '{"ok":true}'}}],
                })
                config = provider.ModelConfig(name="test", model="chat", url=url)
                provider.test_connection(config, "placeholder")
                self.send.assert_called_once()
                request = self.send.call_args.args[-1]
                self.assertEqual(request.url.host, ip)
                self.assertEqual(request.url.port, endpoint.port)
                self.assertEqual(request.url.path, "/v1/chat/completions")
                self.assertEqual(request.headers["host"], endpoint.netloc.decode("ascii"))
                self.assertEqual(request.extensions["sni_hostname"], endpoint.host)

    def test_local_endpoints_rejected_even_among_valid_dns_results(self):
        config = provider.ModelConfig(name="test", model="chat", url="https://gateway.invalid/v1")
        for ip in ("127.0.0.1", "::1", "169.254.1.2", "fe80::1"):
            with self.subTest(ip=ip):
                with self.assertRaises(ValueError):
                    host = f"[{ip}]" if ":" in ip else ip
                    provider.ModelConfig(name="test", model="chat", url=f"https://{host}/v1")
                self.dns.return_value = [address("10.1.2.3"), address(ip)]
                with self.assertRaises(provider.ModelError):
                    provider.request(config, "placeholder", "", {}, 96)
                self.send.assert_not_called()

    def test_gateway_redirect_is_not_followed(self):
        self.dns.return_value = [address("172.16.1.2")]
        self.send.return_value = httpx.Response(307, headers={"Location": "https://other.invalid"})
        config = provider.ModelConfig(name="test", model="chat", url="https://gateway.invalid/v1")
        with self.assertRaisesRegex(provider.ModelError, "307"):
            provider.test_connection(config, "placeholder")
        self.send.assert_called_once()
