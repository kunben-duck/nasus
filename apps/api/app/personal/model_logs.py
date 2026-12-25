"""A diagnostic span per physical model request, independent of task/replay accounting."""
from __future__ import annotations

from contextlib import contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timezone
from itertools import count
import logging
from time import monotonic
from uuid import uuid4

from .model_log_privacy import Redactor
from .model_log_store import Store, encode

_FIELDS = ("source", "project_id", "task_id", "turn_id", "run_id", "activity_id", "role", "model_id", "label")
MAX_BODY = 16 * 1024 * 1024
MAX_FRAMES = 65536


@dataclass
class _Scope:
    # LangGraph can copy the context for the lower-level model handler.
    # Only calls within that particular node share its validation receipt.
    store: Store | None
    fields: dict
    trace_id: str = field(default_factory=lambda: uuid4().hex)
    counter: count = field(default_factory=lambda: count(1))
    last: _Attempt | None = None


_BOUND: ContextVar[_Scope | None] = ContextVar("model_log_binding", default=None)


@contextmanager
def bind(ws=None, **fields):
    """Bind at the actual worker, after task fan-out, never on a shared workspace."""
    parent = _BOUND.get()
    store = getattr(ws, "model_logs", None) if ws is not None else parent and parent.store
    context = parent.fields.copy() if parent and parent.store is store else {}
    context.update(fields)
    scope = _Scope(store, context)
    token = _BOUND.set(scope)
    try:
        yield
    except Exception as exc:
        # Only local, bounded diagnostics. A provider error can have HTTP status 200.
        from .provider import ModelError
        call = scope.last
        if call is not None and isinstance(exc, ModelError):
            if not call.error_code or getattr(exc, "code", "") or call.error_code == "interrupted":
                failure(exc.code or "validation", str(exc), unknown=exc.unknown)
        raise
    finally:
        scope.last = None
        _BOUND.reset(token)


def failure(code, message, unknown=False):
    """A later application-level rejection belongs to this worker's last attempt only."""
    binding = _BOUND.get()
    call = binding and binding.last
    if call is not None:
        with suppress(Exception):
            call.failure(code, message, unknown)
            call.store.annotate(call.id, call.outcome())


class _Disabled:
    detailed = False

    def _skip(self, *args, **kwargs):
        pass

    connected = headers = response = failure = frame = _skip


_OFF = _Disabled()


@contextmanager
def attempt(url, key, body):
    """Diagnostics are best effort. Never retry, suppress or fail the model operation."""
    binding = _BOUND.get()
    call = None
    if binding and binding.store and binding.store.ready:
        binding.last = None
        try:
            store = binding.store
            call = _Attempt(store, binding.fields, binding.trace_id, next(binding.counter), url, key, body)
            store.begin(call, body)
            binding.last = call
        except Exception:
            logging.warning("未能写入本次模型日志，调用仍将继续。")
            call = None
    if call is None:
        yield _OFF
        return
    call.start = monotonic()
    try:
        yield call
    except BaseException:
        if not call.error_code:
            call.failure("interrupted", "调用中断，未取得完整结果。", unknown=True)
        raise
    finally:
        call.end = monotonic()
        try:
            store.finish(call)
        except Exception:
            logging.warning("未能保存本次模型日志结果。")


def _tokens(data):
    usage = data.get("usage")
    if not isinstance(usage, dict):
        return {}
    result = {k: v for k, v in usage.items()
              if k in ("prompt_tokens", "completion_tokens", "total_tokens") and type(v) is int and v >= 0}
    if "total_tokens" not in result and {"prompt_tokens", "completion_tokens"} <= result.keys():
        result["total_tokens"] = result["prompt_tokens"] + result["completion_tokens"]
    return result


class _Attempt:
    def __init__(self, store: Store, fields, trace_id, number, url, key, body):
        self.store = store
        self.redact = Redactor(key)
        self.id = uuid4().hex
        self.start = monotonic()
        self.end = None
        self.received = None
        self.meta = {k: str(fields.get(k) or "")[:256] for k in _FIELDS}
        self.meta["label"] = self.redact.text(self.meta["label"])
        # No credentials, HTTP headers, query parameters, cookies or URL fragments.
        endpoint = str(url.copy_with(username=None, password=None, query=None, fragment=None))
        self.meta.update(id=self.id, trace_id=trace_id, attempt=number,
                         started_at=datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                         model=self.redact.text(body.get("model"))[:160], endpoint=self.redact.text(endpoint)[:560],
                         stream=body.get("stream") is True, http_status=None, request_id="", first_token_ms=None,
                         connect_ms=None, headers_ms=None,
                         served_model="", usage={}, finish_reason="")
        self.error_code = self.error = ""
        self.unknown = self.detailed = self.truncated = False
        self._frames = []
        self.frame_count = self._frame_size = 0
        self._response = None

    def _ms(self):
        return max(0, round(((self.received or self.end or monotonic()) - self.start) * 1000))

    def outcome(self):
        status = "unknown" if self.unknown else "error" if self.error_code else "success"
        return dict(status=status if self.end is not None else "running", error_code=self.error_code, error=self.error)

    def summary(self):
        return dict(self.meta, **self.outcome(), detailed=self.detailed, truncated=self.truncated,
                    elapsed_ms=self._ms(), frame_count=self.frame_count)

    def connected(self, ms):
        self.meta["connect_ms"] = ms

    def headers(self, status, request_id=""):
        self.meta["headers_ms"] = self._ms()
        self.meta["http_status"] = status
        with suppress(Exception):
            self.meta["request_id"] = self.redact.text(request_id)[:160]

    def failure(self, code, safe_reason, unknown=False):
        self.error_code, self.error = "model", "模型调用失败。"
        self.unknown = bool(unknown)
        with suppress(Exception):
            self.error_code = self.redact.text(code)[:80] or "model"
            self.error = self.redact.text(safe_reason)[:600]

    def _observe(self, data, *, frame=False):
        if not isinstance(data, dict):
            return
        if isinstance(data.get("model"), str):
            self.meta["served_model"] = self.redact.text(data["model"])[:160]
        if usage := _tokens(data):
            self.meta["usage"] = {**self.meta["usage"], **usage}
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            if not frame:
                self.failure("envelope", "响应中缺少可用的模型消息。")
            return
        choice = next((c for c in choices if isinstance(c, dict) and c.get("index", 0) == 0), {})
        if isinstance(choice.get("finish_reason"), str):
            self.meta["finish_reason"] = self.redact.text(choice["finish_reason"])[:64]
        if frame:
            delta = choice.get("delta")
            if self.meta["first_token_ms"] is None and isinstance(delta, dict) and (
                    delta.get("content") or delta.get("tool_calls")):
                self.meta["first_token_ms"] = self._ms()
            return
        message = choice.get("message")
        if choice.get("finish_reason") == "length":
            self.failure("output_truncated", "模型输出被截断（finish_reason=length）。")
        elif not isinstance(message, dict):
            self.failure("envelope", "模型消息格式无效。")
        elif message.get("refusal") or choice.get("finish_reason") in ("content_filter", "safety"):
            self.failure("refusal", "模型拒绝回答或触发内容过滤。")
        elif not message.get("content") and not message.get("tool_calls"):
            self.failure("empty", "模型未返回正文或工具调用。")

    def frame(self, data):
        self.meta["stream"] = True
        self.frame_count += 1
        try:
            self._observe(data, frame=True)
            if self.detailed and not self.truncated:
                row = dict(ms=self._ms(), data=data)
                self._frame_size += len(encode(row).encode()) + 1
                if self._frame_size > MAX_BODY or self.frame_count > MAX_FRAMES:
                    self.truncated = True
                else:
                    self._frames.append(row)
        except Exception:
            self.truncated = True

    def response(self, data):
        self.received = monotonic()
        if self.detailed:
            self._response = self.serialize(data)
        with suppress(Exception):
            self._observe(data)
            if isinstance(data, dict) and data.get("error") is not None:
                self.failure("gateway_error", "模型服务在响应体中返回错误。")

    def serialize(self, body, *, frames=False, live=False):
        try:
            value = self.redact.frames(body, live) if frames else self.redact.clean(body)
            result = encode(value)
            if len(result.encode()) <= MAX_BODY:
                return result
        except Exception:
            pass  # Never fall back to writing raw input on redaction errors.
        self.truncated = True
        return "[]" if frames else encode("[内容超限或无法安全处理，未保存]")

    def bodies(self, live=False):
        partial = live or self.unknown or self.truncated or self.meta["finish_reason"] == "length"
        return dict(response=self._response or "null",
                    frames=self.serialize(self._frames.copy(), frames=True, live=partial))
