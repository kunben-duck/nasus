"""External OpenAI-compatible Chat Completions only, without local or mock fallback."""
from __future__ import annotations

import ipaddress
import json
import socket
import ssl
from concurrent.futures import Future
from contextlib import closing
from dataclasses import dataclass
from threading import Lock
from urllib.parse import urlsplit

import httpx
from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_core import PydanticCustomError

from .design import Contract, SYSTEM


def _unusable_address(addr: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    # Private network gateways are valid. Local and non-unicast targets are not.
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return (addr.is_loopback or addr.is_link_local or addr.is_unspecified
            or addr.is_multicast or addr.is_reserved)


class ModelConfig(Contract):
    name: str = Field(min_length=1, max_length=100)
    url: str = Field(min_length=1, max_length=500)
    model: str = Field(min_length=1, max_length=160)

    @field_validator("name", "model")
    @classmethod
    def nonempty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("请填写名称")
        return value.strip()

    @field_validator("url")
    @classmethod
    def external_url(cls, value: str) -> str:
        url = value.strip().rstrip("/")
        try:
            parsed = urlsplit(url)
            port = parsed.port
            httpx.URL(url)
        except (ValueError, httpx.InvalidURL):
            raise PydanticCustomError("model_url", "模型地址格式有误，请检查主机名和端口。") from None
        if parsed.scheme not in ("https", "http") or not parsed.hostname or port == 0:
            raise PydanticCustomError("model_url", "请填写完整的 HTTPS 或 HTTP 模型地址，例如 https://gateway.example.com/v1。")
        if parsed.username is not None:
            raise PydanticCustomError("model_url", "模型地址不能包含账号或密码，请将密钥单独填入 API Key。")
        if "?" in url or "#" in url:
            raise PydanticCustomError("model_url", "模型地址不支持查询参数或片段，请填写不含 ? 和 # 的接口地址。")
        if "\\" in url or any(c.isspace() for c in url):
            raise PydanticCustomError("model_url", "请去掉模型地址中的空白或反斜线。")
        if parsed.hostname.rstrip(".").lower() == "localhost":
            raise PydanticCustomError("model_url", "不支持 localhost，请使用公网或内网模型地址。")
        try:
            addr = ipaddress.ip_address(parsed.hostname)
        except ValueError:
            return url
        if _unusable_address(addr):
            raise PydanticCustomError("model_url", "模型地址不能是回环、链路本地或其他特殊用途地址。")
        return url

    def chat_url(self) -> httpx.URL:
        base = self.external_url(self.url)
        return httpx.URL(base if base.endswith("/chat/completions") else base + "/chat/completions")


class Connection(ModelConfig):
    api_key: SecretStr = Field(min_length=1, max_length=2048)
    allow_http: bool = Field(default=False, exclude=True)

    @model_validator(mode="after")
    def confirm_http(self) -> Connection:
        # Only a new connection needs consent. Saved models have immutable URLs.
        if urlsplit(self.url).scheme == "http" and not self.allow_http:
            raise PydanticCustomError("http_consent", "HTTP 会明文传输 API Key 和请求内容。请确认风险或使用 HTTPS。")
        return self


class ModelError(Exception):
    """A safe, user-visible error. Never include response bodies or request headers."""

    def __init__(self, message: str, *, unknown: bool = False):
        self.unknown = unknown
        super().__init__(message)


@dataclass(frozen=True)
class Reply:
    content: str
    usage: dict
    model: str


def credentials():
    # Avoid importing keychain/native frameworks on the offline startup path.
    import keyring
    backend = keyring.get_keyring()
    if type(backend).__module__ not in {"keyring.backends.macOS", "keyring.backends.Windows"}:
        raise ModelError("未找到系统凭据库，请检查钥匙串或 Windows 凭据管理器。")
    return backend


SERVICE = "Nasus Personal"


def save_key(reference: str, key: str) -> None:
    try:
        credentials().set_password(SERVICE, reference, key)
    except Exception:
        raise ModelError("系统凭据库不可用，模型配置未保存。") from None


def read_key(reference: str) -> str:
    try:
        key = credentials().get_password(SERVICE, reference)
    except Exception:
        key = None
    if not key:
        raise ModelError("无法读取模型密钥，请检查系统凭据库。")
    return key


class ModelKeys:
    """One in-memory key per immutable model ID for this workspace's lifetime."""

    def __init__(self):
        self._lock = Lock()
        self._keys: dict[str, Future[str]] = {}

    def remember(self, reference: str, key: str) -> None:
        loaded = Future()
        loaded.set_result(key)
        with self._lock:
            self._keys[reference] = loaded

    def loaded(self, reference: str) -> bool:
        with self._lock:
            entry = self._keys.get(reference)
            return entry is not None and entry.done()

    def get(self, reference: str) -> str:
        # Share the first OS read (including a denial) between concurrent tasks.
        # Never hold the lock while a native prompt is waiting for the user.
        with self._lock:
            entry = self._keys.get(reference)
            first = entry is None
            if first:
                entry = self._keys[reference] = Future()
        if first:
            try:
                entry.set_result(read_key(reference))
            except BaseException as exc:
                entry.set_exception(exc)
                with self._lock:
                    if self._keys.get(reference) is entry:
                        del self._keys[reference]
                raise
        return entry.result()

    def clear(self) -> None:
        with self._lock:
            self._keys.clear()


def _prepare(url: httpx.URL, key: str, body: dict) -> httpx.Request:
    try:
        host = url.raw_host.decode("ascii")
        port = url.port or (443 if url.scheme == "https" else 80)
        addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        if not addresses:
            raise ModelError("无法解析模型地址，请检查网络或 URL。")
        if any(_unusable_address(ipaddress.ip_address(a[4][0])) for a in addresses):
            raise ModelError("模型域名解析到了本机回环、链路本地或特殊用途地址，请检查 DNS。")
        # Pin this connection to a validated address without changing Host or TLS identity.
        request = httpx.Request(
            "POST", url, json=body, headers={"Authorization": "Bearer " + key},
            extensions={"timeout": httpx.Timeout(120, connect=12).as_dict()},
        )
        if url.scheme == "https":
            request.extensions["sni_hostname"] = host
        request.url = url.copy_with(host=addresses[0][4][0])
        return request
    except OSError:
        raise ModelError("无法解析模型地址，请检查网络或 URL。") from None
    except (ValueError, TypeError, httpx.InvalidURL):
        raise ModelError("请检查模型地址、密钥和请求格式。") from None


def post_chat(url: httpx.URL, key: str, body: dict):
    # Use the system trust store so desktop-managed enterprise CAs work too.
    import truststore
    request = _prepare(url, key, body)
    context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    try:
        # One exchange only. Do not redirect, retry or log the URL.
        with (httpx.HTTPTransport(verify=context, trust_env=False, retries=0) as transport,
              closing(transport.handle_request(request)) as response):
            if response.status_code != 200:
                raise ModelError(f"模型请求失败（HTTP {response.status_code}），请检查地址、模型名、密钥和余额。")
            response.read()
            return response.json()
    except (httpx.ConnectError, httpx.ConnectTimeout):
        if url.scheme == "http":
            raise ModelError("无法连接 HTTP 模型，请检查网络、网关地址和端口。") from None
        raise ModelError("无法连接外部模型，请检查网络、URL 和证书。") from None
    except (httpx.HTTPError, OSError, ValueError):
        raise ModelError("未收到有效响应，结果未知，可能已计费。不会自动重发。", unknown=True) from None


def request(config: ModelConfig, key: str, instruction: str, data: dict, limit: int) -> Reply:
    url = config.chat_url()
    payload = {
        "model": config.model,
        "messages": [
            {"role": "system", "content": SYSTEM + instruction},
            {"role": "user", "content": json.dumps(data, ensure_ascii=False)},
        ],
        "max_tokens": limit,
        "response_format": {"type": "json_object"},
    }
    if url.host == "api.deepseek.com":
        payload["thinking"] = {"type": "disabled"}
    body = post_chat(url, key, payload)
    try:
        choice = body["choices"][0]
        content = choice["message"]["content"]
        if not isinstance(content, str) or not content.strip() or choice.get("finish_reason") == "length":
            raise ValueError
        usage = body.get("usage") or {}
        return Reply(content, {k: usage[k] for k in ("prompt_tokens", "completion_tokens", "total_tokens")
                               if isinstance(usage.get(k), int)}, str(body.get("model", config.model)))
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        raise ModelError("外部模型回复不完整或超出输出限制，请检查模型或缩小需求范围。") from None


def test_connection(config: ModelConfig, key: str) -> None:
    reply = request(config, key, '仅返回 JSON 对象 {"ok":true}。', {"test": True}, 96)
    try:
        if json.loads(reply.content).get("ok") is True:
            return
    except (ValueError, AttributeError):
        pass
    raise ModelError("模型没有按要求返回 JSON，配置未保存。")
