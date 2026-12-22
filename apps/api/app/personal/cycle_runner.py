"""Run only the exact functional HTTP steps approved for a personal test cycle."""
from __future__ import annotations

import asyncio
import codecs
from collections.abc import Callable
from concurrent.futures import Future
from email.message import Message
import ipaddress
import json
import math
import re
import socket
import ssl
from threading import BoundedSemaphore, Thread
from time import monotonic
from typing import Literal, Self
from urllib.parse import parse_qsl, unquote, urlsplit

import httpx
from pydantic import Field, JsonValue, field_validator, model_validator

from .design import Contract
from .storage import Conflict

STEP_SECONDS = 15.0
HTML_SECONDS = 5.0
MAX_RESPONSE = 1024 * 1024
MAX_INPUT = 64 * 1024
_DNS_SLOTS = BoundedSemaphore(4)
_MISSING = object()
_PRIVATE = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")))
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_SECRET = re.compile(
    r"(?i)bearer\s+|(?<![a-z0-9])(?:sk-|ghp_|github_pat_)[\w-]{6,}|-----BEGIN .*PRIVATE KEY|"
    r"(?:password|token|authorization|api[_ -]?key|secret|密码|密钥)[\"']?\s*[:=：]|https?://[^/\s]+@"
)


def _sensitive(name: str) -> bool:
    key = re.sub(r"[\W_]", "", name.casefold())
    return key in {"auth", "key", "pwd", "sid"} or key.endswith((
        "token", "password", "passwd", "credential", "secret", "cookie", "sessionid",
        "authorization", "apikey", "accesskey", "privatekey", "密码", "密钥",
    ))


def _allowed(addr):
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        return _allowed(addr.ipv4_mapped)
    return (not (addr.is_loopback or addr.is_reserved or addr.is_multicast or addr.is_link_local
                 or addr.is_unspecified)
            and (addr.is_global or any(addr in network for network in _PRIVATE)))


def _forbidden(value):
    return any(c.isspace() or ord(c) < 32 or ord(c) == 127 or c in "\\#" for c in value)


def validate_origin(origin: str) -> str:
    """Pure configuration validation. Resolution is deferred until execution."""
    if not origin or len(origin) > 500 or _forbidden(origin) or any(c in origin for c in "@?%"):
        raise ValueError("请填写无账号、凭据或查询参数的 HTTP(S) 测试环境地址。")
    try:
        parsed = urlsplit(origin)
        port = parsed.port
        url = httpx.URL(origin)
        host = url.raw_host.decode("ascii").lower()
    except (ValueError, httpx.InvalidURL):
        raise ValueError("请检查测试环境地址和端口。") from None
    if (parsed.scheme not in ("http", "https") or not host or port == 0 or parsed.netloc.endswith(":")
            or parsed.path not in ("", "/")):
        raise ValueError("环境只填写协议、主机和端口，接口路径请在步骤中设置。")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        if (host.rstrip(".") == "localhost" or len(host) > 253 or re.fullmatch(r"[.0-9]+", host)
                or not all(_LABEL.fullmatch(label) for label in host.rstrip(".").split("."))):
            raise ValueError("请检查测试环境域名。") from None
    else:
        if host == "127.0.0.1" and port:
            return f"{parsed.scheme}://127.0.0.1:{port}"
        if not _allowed(address):
            raise ValueError("仅允许普通测试环境或明确指定端口的 127.0.0.1 本机服务。")
    return str(url).rstrip("/")


def validate_path(path: str) -> str:
    if (not path.startswith("/") or len(path) > 2048 or _forbidden(path)
            or re.search(r"%(?![0-9a-fA-F]{2})", path)):
        raise ValueError("接口路径须以 / 开头，可以包含查询参数。")
    base, _, query = path.partition("?")
    clean = unquote(base, errors="strict")
    if (clean.startswith("//") or "\\" in clean or any(p in (".", "..") for p in clean.split("/"))
            or any(ord(c) < 32 or ord(c) == 127 for c in unquote(path, errors="strict"))):
        raise ValueError("接口路径不能切换主机、包含控制字符或相对目录。")
    if (_SECRET.search(unquote(path)) or any(_sensitive(name) or _SECRET.search(value)
            for name, value in parse_qsl(query, keep_blank_values=True, max_num_fields=100, errors="strict"))):
        raise ValueError("接口路径不能包含账号凭据。")
    return path


def validate_field(field: str) -> str:
    if field and (len(field) > 160 or any(not re.fullmatch(r"[\w-]+", part) or _sensitive(part)
                                        for part in field.split("."))):
        raise ValueError("请填写非敏感的点分 JSON 字段，例如 data.items.0.title。")
    return field


def _check_input(value, depth=0):
    if depth > 24:
        raise ValueError("JSON 层级过多。")
    if isinstance(value, dict):
        for name, item in value.items():
            if _sensitive(name) or _SECRET.search(name):
                raise ValueError("测试步骤不能包含凭据。")
            _check_input(item, depth + 1)
    elif isinstance(value, list):
        for item in value:
            _check_input(item, depth + 1)
    elif isinstance(value, str) and _SECRET.search(value):
        raise ValueError("测试步骤不能包含凭据。")


def _serialize(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _indeterminate(status):
    return status < 200 or 300 <= status < 400 or status in (401, 403, 407, 408, 421, 425, 429) or status >= 500


class Step(Contract):
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"]
    path: str
    body: dict[str, JsonValue] | None = None
    status: int = Field(ge=200, le=599)
    field: str = ""
    expected: JsonValue = None
    html: bool = Field(default=False, strict=True, exclude_if=lambda value: not value)

    _path = field_validator("path")(validate_path)
    _field = field_validator("field")(validate_field)

    @model_validator(mode="after")
    def valid(self) -> Self:
        if self.html and (self.method != "GET" or self.status != 200 or self.field
                          or self.body is not None or self.expected is not None):
            raise ValueError("HTML 可用性检查只支持 GET、HTTP 200，不能附加请求体或 JSON 断言。")
        if _indeterminate(self.status):
            raise ValueError("该状态码无法区分环境问题和业务结果。")
        if self.method == "GET" and self.body is not None:
            raise ValueError("GET 不支持请求体。")
        if self.field and "expected" not in self.model_fields_set:
            raise ValueError("字段断言必须提供预期值。")
        if not self.field and self.expected is not None:
            raise ValueError("字段为空时只能校验状态码。")
        for value in (self.body, self.expected):
            _check_input(value)
            if len(_serialize(value).encode()) > MAX_INPUT:
                raise ValueError("请求体和预期值各自不能超过 64 KiB。")
        return self


class _Unverified(Exception):
    """Contains only fixed messages safe for local evidence and reports."""


def _resolve(host, port, deadline):
    try:
        return str(ipaddress.ip_address(host))  # Already validated literal origin.
    except ValueError:
        pass
    # A platform DNS lookup can ignore socket timeouts. Only the lookup runs on
    # a daemon thread, never the business request. A late result cannot send it.
    if not _DNS_SLOTS.acquire(blocking=False):
        raise _Unverified("环境域名解析繁忙。")
    result = Future()

    def lookup():
        try:
            result.set_result(socket.getaddrinfo(host, port, type=socket.SOCK_STREAM))
        except OSError as exc:
            result.set_exception(exc)
        finally:
            _DNS_SLOTS.release()

    Thread(target=lookup, daemon=True).start()
    addresses = result.result(timeout=max(0, deadline - monotonic()))
    if not addresses or not all(_allowed(ipaddress.ip_address(row[4][0])) for row in addresses):
        raise _Unverified("测试环境域名未解析到可用的普通地址。")
    return addresses[0][4][0]


def _request_parts(step):
    headers = {"Accept": "text/html" if step.html else "application/json", "Accept-Encoding": "identity"}
    payload = None
    if step.body is not None:
        headers["Content-Type"] = "application/json"
        payload = _serialize(step.body).encode()
    return headers, payload


def _check_response(status, media, encoding):
    if _indeterminate(status):
        raise _Unverified(f"HTTP {status}，请核对环境、访问权限和服务状态。")
    if media in ("text/html", "text/event-stream") or encoding.lower() != "identity":
        raise _Unverified(f"HTTP {status}，无法确认业务响应格式。")


_OPENING_TAG = re.compile(
    r"\s*<(!doctype\s+html|/?(?:html|head|meta|link|title|body|header|main|div|section|p|h[1-6]))(?:\s[^<>]*)?/?>",
    re.ASCII | re.IGNORECASE)
# Python's codec registry also contains byte transforms and escape interpreters.
_CHARSET = re.compile(
    r"ascii|utf-(?:8(?:-sig)?|(?:16|32)(?:-[bl]e)?)|iso8859-\d+|cp\d+|"
    r"gb(?:2312|k|18030)|big5(?:hkscs)?|euc[-_]\w+|shift_jis\w*|iso2022_\w+|"
    r"koi8-[urt]|mac-\w+|hz|johab")


def _opening(text):
    # Keep only a contiguous prefix of known structural tags. No page text,
    # attribute values, comments or executable markup can enter the report.
    tags, offset = [], 0
    text = text.lstrip("\ufeff")
    while match := _OPENING_TAG.match(text, offset):
        tags.append("＜" + " ".join(match[1].lower().split()) + "＞")
        offset = match.end()
    return "".join(tags)[:200] or ("（正文已隐藏）" if text else "（空）")


def _html_charset(content_type):
    message = Message()
    message["Content-Type"] = content_type
    declared = [v for k, v in message.get_params()[1:] if k == "charset"]
    if not declared:
        return None
    if (len(declared) != 1 or not isinstance(declared[0], str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,39}", declared[0]) or _SECRET.search(declared[0])):
        raise ValueError
    return declared[0]


class _HtmlCheck:
    """Bounded evidence for one anonymous request, including incomplete transfers."""

    info = "HTTP 未收到响应，Content-Type 未知"

    def __init__(self, deadline):
        self.deadline = deadline

    async def read(self, response):
        status = response.status_code
        types = response.headers.get_list("content-type")
        header = types[0] if len(types) == 1 else ""
        media = header.partition(";")[0].strip().lower()
        if not re.fullmatch(r"[a-z0-9.+-]{1,30}/[a-z0-9.+-]{1,60}", media) or _SECRET.search(media):
            media = "无效" if types else "缺失"
        self.info = f"HTTP {status}，Content-Type {media}"
        if status != 200:
            return "failed", self.info + "，预期 HTTP 200，未重定向或重试。"
        if media != "text/html":
            self.info += "，预期 text/html"
        if response.headers.get("content-encoding", "identity").lower() != "identity":
            raise _Unverified("服务未按请求返回未压缩的正文。")

        try:
            charset = _html_charset(header)
        except (TypeError, ValueError, LookupError) as exc:
            return "failed", self.info + f"，字符集声明无效（{type(exc).__name__}）。"
        self.info += f"，解码字符集 {charset or 'UTF-8'}"
        try:
            codec = codecs.lookup(charset or "utf-8")
            if not _CHARSET.fullmatch(codec.name):
                raise LookupError
            decoder = codec.incrementaldecoder(errors="strict")
            # Match across chunk boundaries but never accept a valid prefix
            # followed by an incomplete transfer or a malformed trailing byte.
            prefix, tail, found = "", "", False
            async for chunk in response.aiter_raw():
                if monotonic() >= self.deadline:
                    raise TimeoutError
                text = decoder.decode(chunk)
                prefix += text[:200 - len(prefix)]
                window = tail + text
                found = found or "<html" in window.lower()
                tail = window[-4:]
            last = decoder.decode(b"", final=True)
            found = found or "<html" in (tail + last).lower()
            prefix += last[:200 - len(prefix)]
        except (UnicodeError, LookupError) as exc:
            return "failed", self.info + f"，解码失败（{type(exc).__name__}）。"
        if monotonic() >= self.deadline:
            raise TimeoutError
        note = "正文包含 <html" if found else "正文未包含 <html"
        passed = media == "text/html" and found
        return ("passed" if passed else "failed"), f"{self.info}，{note}，开头片段 {_opening(prefix)}"


async def _exchange(url, step, target, remaining, html=None):
    # One fresh, direct connection. Pin the validated address, preserve Host and
    # TLS identity, do not inherit cookies, retry requests or follow redirects.
    headers, payload = _request_parts(step)
    request = httpx.Request(step.method, url, headers=headers, content=payload,
                            extensions={"timeout": httpx.Timeout(remaining).as_dict()})
    verify = True
    if url.scheme == "https":
        import truststore
        verify = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        request.extensions["sni_hostname"] = url.raw_host.decode("ascii")
    request.url = url.copy_with(host=target)
    async with asyncio.timeout(html.deadline - monotonic() if html else remaining), httpx.AsyncHTTPTransport(
            verify=verify, trust_env=False, retries=0) as transport:
        response = await transport.handle_async_request(request)
        try:
            status = response.status_code
            if html:
                return status, await html.read(response)
            media = response.headers.get("content-type", "").split(";")[0].strip().lower()
            _check_response(status, media, response.headers.get("content-encoding", "identity"))
            raw = bytearray()
            async for chunk in response.aiter_raw():
                if len(raw) + len(chunk) > MAX_RESPONSE:
                    raise _Unverified(f"HTTP {status}，响应超过 1 MiB。")
                raw.extend(chunk)
            return status, raw, media
        finally:
            await response.aclose()


def _object(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("duplicate field")
    return data


def _finite(value):
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("non-finite value")
    return number


def _request(origin, step):
    deadline = monotonic() + (HTML_SECONDS if step.html else STEP_SECONDS)
    html = _HtmlCheck(deadline) if step.html else None
    try:
        url = httpx.URL(origin + step.path)
        target = _resolve(url.raw_host.decode("ascii"), url.port or (443 if url.scheme == "https" else 80), deadline)
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError
        result = asyncio.run(_exchange(url, step, target, remaining, html))
        if html and monotonic() >= deadline:
            raise TimeoutError
    except _Unverified as exc:
        if html:
            raise _Unverified(f"{html.info}，{exc}") from None
        raise
    except (TimeoutError, httpx.TimeoutException):
        if html:
            raise _Unverified(html.info + f"，HTML 可用性检查超时（{HTML_SECONDS:g} 秒），未重发请求。") from None
        raise _Unverified("测试环境响应超时，未重发请求。") from None
    except (OSError, ValueError, httpx.HTTPError, httpx.InvalidURL):
        if html:
            raise _Unverified(html.info + "，连接或传输异常，未重发请求。") from None
        raise _Unverified("测试环境连接或传输异常，未重发请求。") from None
    return result if html else _decode(step, *result)


def _decode(step, status, raw, media):
    data = None
    if step.field or (status not in (204, 205) and (media == "application/json" or media.endswith("+json"))):
        try:
            data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_object,
                              parse_float=_finite, parse_constant=_finite)
        except (ValueError, RecursionError):
            raise _Unverified(f"HTTP {status}，未收到有效的 JSON。") from None
    return status, data


def _lookup(data, field):
    for key in field.split("."):
        if isinstance(data, dict) and key in data:
            data = data[key]
        elif isinstance(data, list) and key.isascii() and key.isdigit() and int(key) < len(data):
            data = data[int(key)]
        else:
            return _MISSING
    return data


def _same(left, right):
    # JSON booleans and numbers must not match through Python's True == 1.
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(_same(left[k], v) for k, v in right.items())
    if isinstance(left, list):
        return len(left) == len(right) and all(_same(a, b) for a, b in zip(left, right))
    return left == right


def read_build(origin: str, path: str, field: str, *, fetch=None) -> str:
    try:
        if not field:
            raise ValueError
        origin = validate_origin(origin)
        step = Step(method="GET", path=path, status=200, field=field, expected=None)
        status, data = fetch(step) if fetch is not None else _request(origin, step)
        value = _lookup(data, field)
        if status == 200 and type(value) in (str, int):
            name = str(value).strip()
            if name and len(name) <= 120 and not _SECRET.search(name) and not any(ord(c) < 32 for c in name):
                name.encode()
                return name
    except _Unverified as exc:
        raise Conflict(f"构建探测未完成。{exc}") from None
    except ValueError:
        pass
    raise Conflict("构建探测未返回可用的版本号，请检查环境、路径和构建字段。")


def _evaluate(origin, step, fetch=None):
    try:
        status, data = fetch(step) if fetch is not None else _request(origin, step)
    except _Unverified as exc:
        return "unverified", str(exc)
    if step.html:
        return data
    if status != step.status:
        return "failed", f"HTTP {status}，状态码与预期不符。"
    if step.field:
        value = _lookup(data, step.field)
        if value is _MISSING:
            return "failed", f"HTTP {status}，缺少字段 {step.field}。"
        if not _same(value, step.expected):
            if type(value) is not type(step.expected):
                names = {int: "整数", float: "小数", str: "字符串", bool: "布尔值",
                         type(None): "null", dict: "对象", list: "数组"}
                return "failed", f"HTTP {status}，字段 {step.field} 实际类型为{names[type(value)]}，与预期不符。"
            return "failed", f"HTTP {status}，字段 {step.field} 的值与预期不符。"
    return "passed", f"HTTP {status}" + (f"，字段 {step.field} 与预期一致。" if step.field else "。")


def execute(origin: str, case: dict, progress: Callable[[dict], None], *, fetch=None, allow_writes=False) -> dict:
    """Stop at the first failed or indeterminate step. Progress can pause the caller."""
    start = monotonic()
    try:
        origin = validate_origin(origin)
        if not case["case_id"] or not 1 <= len(case["steps"]) <= 12:
            raise ValueError
        steps = [Step.model_validate(s.model_dump() if isinstance(s, Step) else s) for s in case["steps"]]
    except (ValueError, TypeError, KeyError):
        raise Conflict("执行计划无效，请核对测试环境和步骤。") from None
    # A user-authorized browser transport must check the complete scope before
    # issuing even the first GET of a mixed read/write case.
    if fetch is not None and any(step.html for step in steps):
        raise Conflict("HTML 可用性检查不允许使用登录会话，未发送任何请求。")
    if fetch is not None and allow_writes is not True and any(step.method != "GET" for step in steps):
        raise Conflict("本次任务未授权接口写入，未发送任何请求。")
    evidence = []
    for index, step in enumerate(steps, 1):
        begin = monotonic()
        status, actual = _evaluate(origin, step, fetch)
        expected = f"HTTP {step.status}"
        if step.html:
            expected += "，Content-Type 为 text/html，正文包含 <html（不区分大小写）"
        if step.field:
            expected += f"，{step.field} = " + _serialize(step.expected)[:200]
        record = dict(index=index, method=step.method, path=step.path.split("?", 1)[0],
                      expected=expected, actual=actual, status=status,
                      duration_ms=round((monotonic() - begin) * 1000))
        evidence.append(record)
        progress(record.copy())
        if status != "passed":
            break
    summary = f"{len(evidence)} 步全部通过" if status == "passed" else f"第 {index} 步 · {actual}"
    return dict(case_id=case["case_id"], status=status, summary=summary, steps=evidence,
                duration_ms=round((monotonic() - start) * 1000))
