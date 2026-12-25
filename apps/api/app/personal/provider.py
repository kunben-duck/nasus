"""Explicit OpenAI-compatible Chat Completions endpoints, including local models."""
from __future__ import annotations

import ipaddress
import json
import re
import socket
import ssl
from collections.abc import Callable
from concurrent.futures import Future
from contextlib import closing, contextmanager
from dataclasses import dataclass
from itertools import chain
from threading import Lock
from time import monotonic
from urllib.parse import urlsplit

import httpx
from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_core import PydanticCustomError

from . import chat_stream
from .design import Contract, SYSTEM

READ_TIMEOUT_SECONDS = 120
SSE_FIELDS = (b"data:", b"event:", b":", b"id:", b"retry:")


def _unusable_address(addr: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    # Private gateways are valid. A DNS result can never authorize a local model.
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return (addr.is_loopback or addr.is_link_local or addr.is_unspecified
            or addr.is_multicast or addr.is_reserved)


def _local_target(host: str) -> str | None:
    """Pin explicit loopback hosts without trusting DNS or the hosts file."""
    if host in ("localhost", "127.0.0.1"):
        return "127.0.0.1"
    # Match exactly ::1, never mapped IPv4, scoped addresses or zone names.
    if ":" in host and "%" not in host and "." not in host:
        try:
            if ipaddress.IPv6Address(host) == ipaddress.IPv6Address("::1"):
                return "::1"
        except ValueError:
            pass
    return None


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
    def model_url(cls, value: str) -> str:
        url = value.strip().rstrip("/")
        try:
            parsed = urlsplit(url)
            port = parsed.port
            endpoint = httpx.URL(url)
        except (ValueError, httpx.InvalidURL):
            raise PydanticCustomError("model_url", "模型地址格式有误，请检查主机名和端口。") from None
        if parsed.scheme not in ("https", "http") or not parsed.hostname or port == 0 or parsed.netloc.endswith(":"):
            raise PydanticCustomError("model_url", "请填写完整的 HTTPS 或 HTTP 模型地址，例如 https://gateway.example.com/v1。")
        if parsed.username is not None:
            raise PydanticCustomError("model_url", "模型地址不能包含账号或密码，请将密钥单独填入 API Key。")
        if "?" in url or "#" in url:
            raise PydanticCustomError("model_url", "模型地址不支持查询参数或片段，请填写不含 ? 和 # 的接口地址。")
        if "\\" in url or any(c.isspace() for c in url):
            raise PydanticCustomError("model_url", "请去掉模型地址中的空白或反斜线。")
        host = endpoint.raw_host.decode("ascii")
        local = _local_target(parsed.hostname)
        if local != _local_target(host) or (not local and host.rstrip(".") in {"localhost", "127.0.0.1"}):
            raise PydanticCustomError("model_url", "本地模型请直接使用 127.0.0.1、localhost 或 [::1]。")
        if local:
            return url
        try:
            addr = ipaddress.ip_address(parsed.hostname)
        except ValueError:
            return url
        if _unusable_address(addr):
            raise PydanticCustomError("model_url", "不支持此特殊用途地址。本机回环请使用 127.0.0.1、localhost 或 [::1]。")
        return url

    @property
    def is_local(self) -> bool:
        return _local_target(urlsplit(self.url).hostname or "") is not None

    def chat_url(self) -> httpx.URL:
        base = self.model_url(self.url)
        return httpx.URL(base if base.endswith("/chat/completions") else base + "/chat/completions")


class Connection(ModelConfig):
    api_key: SecretStr = Field(default=SecretStr(""), max_length=2048)
    allow_local: bool = Field(default=False, exclude=True)
    allow_http: bool = Field(default=False, exclude=True)

    @model_validator(mode="after")
    def confirm_endpoint(self) -> Connection:
        # Only a new connection needs consent. Saved models have immutable URLs.
        if self.is_local != self.allow_local:
            raise PydanticCustomError("local_consent", "请核对本机回环地址并单独确认本地模型连接。")
        if not self.is_local and not self.api_key.get_secret_value().strip():
            raise PydanticCustomError("model_key_required", "外部模型需要填写 API Key。")
        if urlsplit(self.url).scheme == "http" and not self.allow_http:
            raise PydanticCustomError("http_consent", "HTTP 会明文传输 API Key 和请求内容。请确认风险或使用 HTTPS。")
        return self


class ModelError(Exception):
    """A safe, user-visible error. Never include response bodies or request headers."""

    def __init__(self, message: str, *, unknown: bool = False, code: str = "", status: int | None = None):
        # Only internal categories and the HTTP status. Never copy remote error fields here.
        self.code = code
        self.status = status
        self.unknown = unknown
        super().__init__(message)


class ImageInputRejected(ModelError):
    """The gateway explicitly rejected an image part before inference."""

    def __init__(self, status: int | None = None, *, unsupported: bool = False):
        self.unsupported = unsupported
        super().__init__("模型服务拒绝图像输入。", code="image_rejected", status=status)


class OutputTruncated(ModelError):
    """An explicit length stop on a structured request. Never carry partial model text."""

    def __init__(self, limit: int, used: int | None):
        self.limit = limit
        self.used = used
        self.node = ""
        usage = f"，服务返回的输出用量为 {used} Token" if used is not None else ""
        super().__init__(f"模型输出被截断（finish_reason=length）。本次请求上限为 {limit} Token{usage}。"
                         "未采用不完整结果。请核对模型和网关的输出上限及上下文长度。")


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
        # An explicitly saved authentication mode is not a missing OS credential.
        self._keyless: set[str] = set()

    def register_keyless(self, reference: str) -> None:
        with self._lock:
            self._keyless.add(reference)

    def remember(self, reference: str, key: str) -> None:
        loaded = Future()
        loaded.set_result(key)
        with self._lock:
            self._keys[reference] = loaded

    def loaded(self, reference: str) -> bool:
        with self._lock:
            entry = self._keys.get(reference)
            return reference in self._keyless or (entry is not None and entry.done())

    def get(self, reference: str) -> str:
        # Share the first OS read (including a denial) between concurrent tasks.
        # Never hold the lock while a native prompt is waiting for the user.
        with self._lock:
            if reference in self._keyless:
                return ""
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
        target = _local_target(host)
        key = key.strip()
        if target is None:
            if not key:
                raise ModelError("外部模型需要填写 API Key。", code="configuration")
            port = url.port or (443 if url.scheme == "https" else 80)
            addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            if not addresses:
                raise ModelError("无法解析模型地址，请检查网络或 URL。", code="dns")
            if any(_unusable_address(ipaddress.ip_address(a[4][0])) for a in addresses):
                raise ModelError("模型域名解析到了本机回环、链路本地或特殊用途地址，请检查 DNS。", code="dns")
            target = addresses[0][4][0]
        # Pin this connection to a validated address without changing Host or TLS identity.
        accept = "text/event-stream, application/json" if body.get("stream") else "application/json"
        headers = {"Accept": accept}
        if key:
            headers["Authorization"] = "Bearer " + key
        request = httpx.Request(
            "POST", url, json=body, headers=headers,
            extensions={"timeout": httpx.Timeout(READ_TIMEOUT_SECONDS, connect=12).as_dict()},
        )
        if url.scheme == "https":
            request.extensions["sni_hostname"] = host
        request.url = url.copy_with(host=target)
        return request
    except OSError:
        raise ModelError("无法解析模型地址，请检查网络或 URL。", code="dns") from None
    except (ValueError, TypeError, httpx.InvalidURL):
        raise ModelError("请检查模型地址、密钥和请求格式。", code="configuration") from None


def _unknown(reason: str, code: str = "transport") -> ModelError:
    return ModelError(f"{reason}结果未知，可能已计费。不会自动重发。", unknown=True, code=code)


def _has_image(body: dict) -> bool:
    return any(
        isinstance(part, dict) and part.get("type") == "image_url" and part.get("image_url")
        for message in body.get("messages") or []
        if isinstance(message, dict) and isinstance(message.get("content"), list)
        for part in message["content"]
    )


def _inferhub_image_rejection(raw: str | bytearray) -> bool:
    """InferHub may wrap its preflight error in HTTP 200 or an SSE event.

    Require the exact code *and* message, with no other output, duplicate
    keys or conflicting nested/top-level fields. Never search model text.
    """
    if len(raw) > 8192:
        return False

    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError
        return obj

    def matches(obj):
        return (isinstance(obj, dict) and obj.keys() == {"error_code", "error_msg"}
                and obj["error_code"] == "InferHub.001001020.406"
                and isinstance(obj["error_msg"], str)
                and obj["error_msg"].strip().removesuffix(".").lower() == "the request model is not multimodal")

    try:
        obj = json.loads(raw, object_pairs_hook=unique)
    except (ValueError, RecursionError):
        return False
    if not isinstance(obj, dict) or obj.pop("text", "[DONE]") != "[DONE]":
        return False
    if "error" in obj:
        return matches(obj.pop("error")) and (not obj or matches(obj))
    return matches(obj)


def _read_completion(response: httpx.Response, log, *, on_delta: Callable[[str], None] | None = None,
                     image: bool = False):
    # Sniff the wire format. Gateways can return SSE even with stream=false and
    # application/json, or label a normal JSON response as text/event-stream.
    media = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    chunks = iter(response.iter_bytes())
    raw = bytearray()
    for chunk in chunks:
        raw.extend(chunk)
        if len(raw) < 3 and b"\xef\xbb\xbf".startswith(raw):
            continue
        prefix = raw.removeprefix(b"\xef\xbb\xbf").lstrip()
        if not prefix:
            continue
        if prefix.startswith(SSE_FIELDS):
            try:
                return chat_stream.collect(chain((bytes(raw),), chunks), on_delta=on_delta, on_frame=log.frame,
                                           preflight_rejection=_inferhub_image_rejection if image else None)
            except chat_stream.OutputError:
                raise _unknown("记录模型实时输出时中断。") from None
            except chat_stream.PreflightRejected:
                raise ImageInputRejected(response.status_code, unsupported=True) from None
            except chat_stream.GatewayError:
                raise _unknown("网关在 HTTP 200 的 SSE 事件流中返回了错误。") from None
            except chat_stream.IncompleteStream:
                raise _unknown("HTTP 200 的 SSE 事件流提前结束，未收到完成标记。") from None
            except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
                raise _unknown("HTTP 200 的 SSE 响应格式异常，请检查 Chat Completions 事件。") from None
        if not any(field.startswith(prefix) for field in SSE_FIELDS):
            break
    for chunk in chunks:
        raw.extend(chunk)
    try:
        data = json.loads(raw)
        if (image and isinstance(data, dict) and ("error" in data or "error_code" in data)
                and _inferhub_image_rejection(raw)):
            log.response(data)
            raise ImageInputRejected(response.status_code, unsupported=True)
        return data
    except (ValueError, RecursionError):
        if log.detailed:
            log.response(raw.decode("utf-8", errors="replace"))
        prefix = raw.lstrip()[:64].lower()
        if not prefix:
            reason = "HTTP 200 响应正文为空，请检查网关的上游响应。"
        elif prefix.startswith((b"<!doctype html", b"<html")) or media == "text/html":
            reason = "HTTP 200 返回了 HTML 页面，请核对 Chat Completions 接口路径和网关访问策略。"
        elif media == "text/event-stream":
            reason = "HTTP 200 的 SSE 响应缺少有效的 data 事件。"
        else:
            reason = "HTTP 200 响应正文无法解析为 JSON，请检查网关返回格式和内容是否完整。"
        raise _unknown(reason) from None


# Some OpenAI-compatible proxies have only a generic invalid_request_error.
# Match complete, unambiguous phrases in error.message, never a substring,
# arbitrary HTML/plain text, or a model's reply. Never copy them into the
# public exception. Only the opt-in diagnostic recorder sees the error body.
_NO_IMAGES = re.compile(
    r"(?:this |the |selected |the selected |current |the current )?model does not support "
    r"(?:images?|image inputs?|image URLs?|vision|multimodal inputs?)"
    r"|(?:image inputs?|images?|image URLs?|vision|multimodal inputs?) (?:is|are) not supported"
    r"(?: (?:by|for|in) (?:this|the|the selected|the current) model)?"
    r"|invalid content type\. image_url is only supported by certain models"
    r"|(?:该|此|当前|当前所选)?模型(?:暂)?不支持(?:图片|图像|多模态)(?:输入)?", re.I)
_NO_FORMAT = re.compile(
    r"(?:(?:this |the )?model does not support |(?:unsupported|unrecognized) (?:request )?parameter[: ]+)"
    r"['\"]?response_format['\"]?"
    r"|['\"]?response_format['\"]? is not supported(?: (?:by|for|in) this model)?"
    r"|(?:该|此|当前)?模型(?:暂)?不支持\s*response_format(?:\s*参数)?", re.I)
_IMAGE_PARAM = re.compile(r"(?:messages(?:\[\d+\]|\.\d+)\.content(?:\[\d+\]|\.\d+)\.)?"
                          r"(?:image|image_url|input_image)(?:\.url)?")
_GENERIC_ERRORS = {"", "invalid_request_error", "invalid_request", "bad_request", "unsupported_parameter",
                   "unsupported_value", "unsupported_media_type", "invalid_value", "invalid_type"}


def _http_error(response, code="http"):
    return ModelError(f"模型请求失败（HTTP {response.status_code}），请检查地址、模型名、密钥和余额。",
                      code=code, status=response.status_code)


def _error_content(response: httpx.Response, log, *, preflight: bool) -> bytearray | None:
    # Preserve the 8 KiB compatibility probe. Other failures used to require
    # only the status. Never drain an open-ended error stream for diagnostics.
    if not preflight:
        if not log.detailed:
            return None
        length = response.headers.get("content-length", "")
        if not response.is_stream_consumed and (not length.isdecimal() or len(length) > 6 or int(length) > 8192):
            log.response("[错误正文长度未知或超过 8 KiB，未读取]")
            return None
    raw = bytearray()
    try:
        for chunk in response.iter_bytes():
            if len(raw) + len(chunk) > 8192:
                if log.detailed:
                    log.response("[错误正文超过 8 KiB，未保留]")
                return None
            raw.extend(chunk)
    except (httpx.HTTPError, httpx.StreamError, OSError, ValueError):
        if log.detailed:
            log.response("[错误正文读取中断]")
        return None
    if log.detailed and raw:
        try:
            data = json.loads(raw)
        except (ValueError, RecursionError):
            data = raw.decode("utf-8", errors="replace")
        log.response(data)
    return raw


def _parameter_error(raw: bytearray, status: int) -> tuple[str, str] | None:
    """Project a small, unambiguous rejection to a code and parameter only."""
    receipts = {"usage", "choices", "output", "finish_reason", "tool_calls", "function_call", "refusal"}

    def unique(pairs):
        fields = dict(pairs)
        if len(fields) != len(pairs) or receipts.intersection(fields):
            raise ValueError
        return fields

    try:
        if not raw and status == 415:
            return "unsupported_media_type", ""
        data = json.loads(raw, object_pairs_hook=unique)
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("error"), dict):
        return None
    error = data["error"]
    code, param, message = error.get("code"), error.get("param"), error.get("message")
    if not all(value is None or isinstance(value, str) for value in (code, param)):
        return None
    code, param = code or "", param or ""
    if code in _GENERIC_ERRORS and isinstance(message, str) and len(message) <= 256:
        text = message.strip().removesuffix(".").removesuffix("。")
        if _NO_IMAGES.fullmatch(text):
            code = "unsupported_image_input"
        elif _NO_FORMAT.fullmatch(text):
            code = "unsupported_response_format"
    return code, param


def _request_fallback(response: httpx.Response, body: dict, log) -> dict | None:
    """Only the UI controller can opt to retry an image or JSON mode rejection."""
    status = response.status_code
    candidate = status in (400, 415, 422)
    image = (candidate or status == 406) and _has_image(body)
    preflight = image or (candidate and (body.get("stream") is True or bool(body.get("response_format"))))
    raw = _error_content(response, log, preflight=preflight)
    if not preflight or raw is None:
        return None
    # Some proxies keep SSE framing even for 4xx responses. Only inspect
    # the already bounded body, never stream a model's error to the UI.
    if image and raw.removeprefix(b"\xef\xbb\xbf").lstrip().startswith(SSE_FIELDS):
        try:
            chat_stream.collect([bytes(raw)], preflight_rejection=_inferhub_image_rejection)
        except chat_stream.PreflightRejected:
            raise ImageInputRejected(status, unsupported=True) from None
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
            pass
        return None
    if image and _inferhub_image_rejection(raw):
        raise ImageInputRejected(status, unsupported=True)
    if not candidate:
        return None
    error = _parameter_error(raw, status)
    if not error:
        return None
    code, param = error
    image_field = bool(_IMAGE_PARAM.fullmatch(param))
    if image and (not param or image_field):
        # Refusal of this particular file does not imply that the endpoint
        # lacks vision support. Only the latter may be remembered across cases.
        unsupported = code in {"unsupported_image", "unsupported_image_input", "image_not_supported",
                               "image_input_not_supported", "image_url_not_supported", "unsupported_image_url",
                               "image_inputs_not_supported"} or (image_field and code == "unsupported_parameter")
        invalid_file = code in {"unsupported_image_type", "unsupported_image_format", "invalid_image",
                                "invalid_image_url", "invalid_image_format", "image_too_large"}
        invalid_field = image_field and code in {"unsupported_value", "unsupported_media_type",
                                                 "invalid_value", "invalid_type"}
        if unsupported or invalid_file or invalid_field or (status == 415 and code == "unsupported_media_type"):
            raise ImageInputRejected(status, unsupported=unsupported)
    if status == 415:
        return None
    format_field = param in {"response_format", "response_format.type"}
    if body.get("response_format") and (not param or format_field):
        if code == "unsupported_response_format" or (format_field and code in {"unsupported_parameter", "unsupported_value"}):
            raise _http_error(response, "format_rejected")
    if param in {"max_tokens", "max_completion_tokens"}:
        raise _http_error(response, "token_parameter")
    if format_field:
        raise _http_error(response, "format_parameter")
    if body.get("stream") is not True or param != "stream":
        return None
    if code == "unsupported_parameter":
        return {k: v for k, v in body.items() if k != "stream"}
    if code == "unsupported_value":
        return body | {"stream": False}
    return None


def _connect_timer(log):
    # httpcore trace metadata also contains request headers, streams and
    # exceptions. Observe only the event name and never retain that metadata.
    started = None

    def trace(name, _info):
        nonlocal started
        if name == "connection.connect_tcp.started":
            started = monotonic()
        elif started is not None and name in ("connection.connect_tcp.complete", "connection.connect_tcp.failed"):
            log.connected(max(0, round((monotonic() - started) * 1000)))
            started = None

    return trace


@contextmanager
def _response(url: httpx.URL, key: str, body: dict, log, *, ipv6: bool):
    # Use the system trust store so desktop-managed enterprise CAs work too.
    import truststore
    request = _prepare(url, key, body)
    if ipv6:
        # The IPv4 attempt could not connect. Retain the original Host and TLS name.
        request.url = request.url.copy_with(host="::1")
    context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    stage = "等待模型响应头"
    try:
        # Never retry an ambiguous request, even if no text has arrived.
        with httpx.HTTPTransport(verify=context, trust_env=False, retries=0) as transport:
            request.extensions["trace"] = _connect_timer(log)
            try:
                response = transport.handle_request(request)
            except (httpx.ConnectError, httpx.ConnectTimeout):
                if ipv6 or url.raw_host != b"localhost":
                    raise
                yield None
                return
            finally:
                request.extensions.pop("trace", None)
            with closing(response):
                stage = f"读取 HTTP {response.status_code} 响应正文"
                yield response
    except (httpx.ConnectError, httpx.ConnectTimeout):
        if _local_target(url.raw_host.decode("ascii")):
            raise ModelError("无法连接本地模型，请核对服务是否启动、监听地址、端口和协议。", code="connect") from None
        if url.scheme == "http":
            raise ModelError("无法连接 HTTP 模型，请检查网络、网关地址和端口。", code="connect") from None
        raise ModelError("无法连接外部模型，请检查网络、URL 和证书。", code="connect") from None
    except httpx.ReadTimeout:
        raise _unknown(f"{stage}超时（单次读取上限 {READ_TIMEOUT_SECONDS} 秒）。", "read_timeout") from None
    except httpx.WriteTimeout:
        raise _unknown("向模型网关发送请求超时。", "write_timeout") from None
    except httpx.WriteError:
        raise _unknown("向模型网关发送请求时连接中断。") from None
    except httpx.DecodingError:
        raise _unknown("无法解码模型响应，请检查网关的内容编码和压缩格式。") from None
    except httpx.RemoteProtocolError:
        raise _unknown(f"{stage}时连接提前关闭或 HTTP 协议异常。") from None
    except httpx.ReadError:
        raise _unknown(f"{stage}时连接中断。") from None
    except (httpx.HTTPError, OSError, ValueError):
        raise _unknown("模型请求传输异常。") from None


def post_chat(url: httpx.URL, key: str, body: dict, *,
              on_delta: Callable[[str], None] | None = None):
    from . import model_logs

    # Each connection or explicitly rejected stream attempt has its own row.
    # Finish it before starting a fallback, so timing and status stay independent.
    ipv6 = False
    while True:
        with model_logs.attempt(url, key, body) as log:
            try:
                with _response(url, key, body, log, ipv6=ipv6) as response:
                    if response is None:
                        log.failure("connect_ipv4", "localhost 的 IPv4 连接未建立，将尝试 IPv6。")
                        ipv6 = True
                        continue
                    request_id = response.headers.get("x-request-id") or response.headers.get("request-id", "")
                    log.headers(response.status_code, request_id)
                    if response.status_code == 200:
                        data = _read_completion(response, log, on_delta=on_delta, image=_has_image(body))
                        log.response(data)
                        return data
                    fallback = _request_fallback(response, body, log)
                    if fallback is None:
                        raise _http_error(response)
                    log.failure("stream_rejected", "网关明确拒绝流式参数，将尝试非流式请求。")
                    body, ipv6 = fallback, False
            except ModelError as exc:
                log.failure(exc.code or "model", str(exc), unknown=exc.unknown)
                raise


def request(config: ModelConfig, key: str, instruction: str, data: dict, limit: int, *, plain=False) -> Reply:
    url = config.chat_url()
    payload = {
        "model": config.model,
        "messages": [
            {"role": "system", "content": SYSTEM + instruction},
            {"role": "user", "content": json.dumps(data, ensure_ascii=False)},
        ],
        "max_tokens": limit,
        "stream": False,
    }
    if not plain:
        payload["response_format"] = {"type": "json_object"}
    if url.host == "api.deepseek.com":
        payload["thinking"] = {"type": "disabled"}
    body = post_chat(url, key, payload)
    try:
        choice = body["choices"][0]
        if choice.get("finish_reason") == "length":
            raise ModelError(f"模型输出被截断，本次请求的输出上限为 {limit} 个 Token。")
        content = choice["message"]["content"]
        if (choice.get("finish_reason") not in (None, "stop") or choice["message"].get("tool_calls")
                or not isinstance(content, str) or not content.strip()):
            raise ValueError
        usage = body.get("usage") or {}
        return Reply(content, {k: usage[k] for k in ("prompt_tokens", "completion_tokens", "total_tokens")
                               if isinstance(usage.get(k), int)}, str(body.get("model", config.model)))
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        raise ModelError("模型回复不完整或超出输出限制，请检查模型或缩小需求范围。") from None


def test_connection(config: ModelConfig, key: str) -> None:
    instruction = '仅返回 JSON 对象 {"ok":true}。'
    try:
        reply = request(config, key, instruction, {"test": True}, 96)
    except ModelError as exc:
        # Otherwise a plain-only UI controller could never reach the compatibility check.
        if exc.unknown or exc.code != "format_rejected" or exc.status not in (400, 422):
            raise
        reply = request(config, key, instruction, {"test": True}, 96, plain=True)
    try:
        if json.loads(reply.content).get("ok") is True:
            return
    except (ValueError, AttributeError):
        pass
    raise ModelError("模型没有按要求返回 JSON，配置未保存。")
