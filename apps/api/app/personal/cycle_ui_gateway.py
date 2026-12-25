"""Classify UI model outcomes without retaining prompts, raw replies or remote errors.

A call may signal an adaptation but never triggers another transport request here.
The browser's decision loop owns the call budget, cancellation and trace.
"""
from __future__ import annotations

import json
from threading import Lock
from time import monotonic
from weakref import WeakKeyDictionary

from . import provider

INITIAL_LIMIT = 256
EXPANDED_LIMIT = 1024
_CACHE_SECONDS = 900
_WORKSPACES = WeakKeyDictionary()
_LOCK = Lock()


class Capabilities:
    """Short-lived observations from authorized calls. They grant no permissions."""

    def __init__(self):
        self._revisions = {"image": 0, "json_mode": 0}
        self._observations = dict.fromkeys(("image", "json_mode", "plain", "preferred"), ("unknown", 0))

    def record(self, feature, outcome):
        with _LOCK:
            now = monotonic()
            current, until = self._observations[feature]
            if outcome == "unstable" and current == "rejected" and until > now:
                return
            if outcome == "rejected" and feature in self._revisions:
                self._revisions[feature] += 1
            self._observations[feature] = (outcome, now + _CACHE_SECONDS)
            if outcome in {"rejected", "unstable"} and self._observations["preferred"][0] == feature:
                self._observations["preferred"] = ("unknown", 0)

    def revision(self):
        with _LOCK:
            return self._revisions.copy()

    def success(self, plain, image, revision):
        mode = "plain" if plain else "json_mode"
        with _LOCK:
            expiry = monotonic() + _CACHE_SECONDS
            # An older, slower call (including a timed-out worker thread)
            # cannot override a newer explicit rejection on a parallel node.
            if plain or self._revisions["json_mode"] == revision["json_mode"]:
                self._observations[mode] = ("accepted", expiry)
                self._observations["preferred"] = (mode, expiry)
            if image and self._revisions["image"] == revision["image"]:
                self._observations["image"] = ("accepted", expiry)

    def snapshot(self, *, full=False):
        with _LOCK:
            now = monotonic()
            return {name: value if until > now else "unknown"
                    for name, (value, until) in self._observations.items()
                    if full or name in {"image", "json_mode"}}


def capabilities(ws, reference):
    """Model IDs are immutable. Do not let one workspace influence another."""
    if not ws or not isinstance(reference, str) or not reference:
        return Capabilities()
    with _LOCK:
        try:
            models = _WORKSPACES.setdefault(ws, {})
        except TypeError:  # Standalone delegates may use a lightweight fixture.
            return Capabilities()
        return models.setdefault(reference, Capabilities())


class Diagnostic(provider.ModelError):
    """Only a local message and optional numeric HTTP status may reach evidence."""

    def __init__(self, code, text, status=None, *, unknown=False):
        if type(status) is not int or not 100 <= status <= 599:
            status = None
        prefix = f"HTTP {status} · " if status else ""
        if unknown:
            text += "结果未知，可能已计费，未自动重发。"
        super().__init__(prefix + text, unknown=unknown, code=code, status=status)


class ImageRejected(Diagnostic):
    def __init__(self, status=None):
        super().__init__("image_rejected", "模型服务明确拒绝图片，本用例改用本机画面对比。", status)


class FormatRejected(Diagnostic):
    def __init__(self, status):
        super().__init__("format_rejected", "网关明确不支持 response_format，改由本机严格校验 JSON。", status)


class Truncated(Diagnostic):
    def __init__(self):
        super().__init__("output_truncated", f"模型输出被截断（finish_reason=length），未采用结果。本次上限 {INITIAL_LIMIT} Token。", 200)


def decision_prefix(content, allowed):
    """Allow expansion only for an empty reply or a prefix of a currently valid decision."""
    if content is None:
        return True
    if not isinstance(content, str) or len(content) > 1024:
        return False
    if not content.isascii():
        return False
    # Identifiers and actions are ASCII. Only object whitespace outside a
    # string may be discarded. Never repair an arbitrary reply into a choice.
    chunks = content.split('"')
    for index in range(0, len(chunks), 2):
        chunks[index] = chunks[index].translate(str.maketrans("", "", " \n\r\t"))
    prefix = '"'.join(chunks)
    return not prefix or any(
        json.dumps(pair, separators=(",", ":")).startswith(prefix)
        for action, identity in allowed
        for pair in (dict(action=action, id=identity), dict(id=identity, action=action)))


_NETWORK = {
    "dns": "无法解析模型地址，请核对网关及其 DNS 配置。",
    "connect": "连接模型服务失败，请核对网关、端口和证书。",
    "configuration": "模型地址、密钥或请求配置不可用。",
    "read_timeout": "读取模型响应超时。",
    "write_timeout": "向模型网关发送请求超时。",
    "transport": "模型请求传输或响应解析异常。",
    "token_parameter": "网关拒绝输出长度参数，请核对 max_tokens 和模型输出上限。",
    "format_parameter": "网关拒绝 response_format 参数，未确认是否支持 JSON 模式。",
}


def failure(exc: provider.ModelError, *, image: bool) -> Diagnostic:
    """Use typed local metadata only. Generic status codes cannot authorize fallback."""
    if exc.code in _NETWORK:
        return Diagnostic(exc.code, _NETWORK[exc.code], exc.status, unknown=exc.unknown)
    if exc.unknown:
        return Diagnostic("unknown", "未能确认模型服务的响应。", unknown=True)
    status = exc.status
    if type(status) is int and 100 <= status <= 599:
        if status in (401, 403):
            return Diagnostic("access", "请核对主控模型的凭据与网关访问权限。", status)
        if status == 429:
            return Diagnostic("rate_limit", "模型服务限流或额度不足，请核对网关配额。", status)
        if status >= 500:
            return Diagnostic("service", "模型服务或上游网关异常，请核对服务状态。", status)
        if status in (400, 415, 422):
            mode = "携图" if image else "纯文本"
            return Diagnostic("parameters", f"网关拒绝{mode}请求，未明确指出不支持的参数，请核对请求格式和模型能力。", status)
        return Diagnostic("http", "模型请求未成功，请核对接口路径及模型配置。", status)
    return Diagnostic("model", "未取得可用的主控响应，请检查模型配置和网关。")
