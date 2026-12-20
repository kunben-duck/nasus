"""External OpenAI-compatible Chat Completions only, without local or mock fallback."""
from __future__ import annotations

import ipaddress
import json
import socket
from concurrent.futures import Future
from dataclasses import dataclass
from threading import Lock
from urllib.parse import urlsplit

import httpx
from pydantic import Field, SecretStr, field_validator

from .design import Contract, SYSTEM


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
    def external_https(cls, value: str) -> str:
        url = value.strip().rstrip("/")
        parsed = urlsplit(url)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
                or parsed.fragment or parsed.query or "\\" in url or parsed.port == 0
                or parsed.hostname.rstrip(".").lower() == "localhost"
                or any(c.isspace() for c in url)):
            raise ValueError("请填写外部 HTTPS 地址")
        try:
            addr = ipaddress.ip_address(parsed.hostname)
        except ValueError:
            return url
        if not addr.is_global:
            raise ValueError("仅支持外部模型")
        return url


class Connection(ModelConfig):
    api_key: SecretStr = Field(min_length=1, max_length=2048)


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


def request(config: ModelConfig, key: str, instruction: str, data: dict, limit: int) -> Reply:
    url = config.url if config.url.endswith("/chat/completions") else config.url + "/chat/completions"
    host = urlsplit(url)
    try:
        addresses = socket.getaddrinfo(host.hostname, host.port or 443, type=socket.SOCK_STREAM)
    except OSError:
        raise ModelError("无法解析模型地址，请检查网络或 URL。") from None
    if not addresses or any(not ipaddress.ip_address(a[4][0]).is_global for a in addresses):
        raise ModelError("模型地址必须指向外部 HTTPS 服务。")
    payload = {
        "model": config.model,
        "messages": [
            {"role": "system", "content": SYSTEM + instruction},
            {"role": "user", "content": json.dumps(data, ensure_ascii=False)},
        ],
        "max_tokens": limit,
        "response_format": {"type": "json_object"},
    }
    if host.hostname == "api.deepseek.com":
        payload["thinking"] = {"type": "disabled"}
    try:
        with httpx.Client(trust_env=False, timeout=httpx.Timeout(120, connect=12),
                          follow_redirects=False) as client:
            response = client.post(url, json=payload, headers={"Authorization": "Bearer " + key})
    except (httpx.ConnectError, httpx.ConnectTimeout):
        raise ModelError("无法连接外部模型，请检查网络、URL 和证书。") from None
    except httpx.HTTPError:
        raise ModelError("请求中断，结果未知，可能已计费。不会自动重发。", unknown=True) from None
    if response.status_code != 200:
        raise ModelError(f"模型请求失败（HTTP {response.status_code}），请检查地址、模型名、密钥和余额。")
    try:
        body = response.json()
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
