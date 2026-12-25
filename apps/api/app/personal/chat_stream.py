"""Adapt a gateway's Chat Completions event stream to a single completion."""
from __future__ import annotations

import codecs
import io
import json
from collections.abc import Callable, Iterable, Iterator


class OutputError(Exception):
    """Local streaming stopped while the HTTP request was still in flight."""


class GatewayError(ValueError):
    """An explicit failure event. The exception never carries its payload."""


class PreflightRejected(GatewayError):
    """The sole data event was a recognized pre-inference rejection."""


class IncompleteStream(ValueError):
    """The HTTP body ended without any completion marker."""


def _lines(chunks: Iterable[bytes]) -> Iterator[str]:
    # HTTP chunks may split a UTF-8 code point or the CRLF between two fields.
    decoder = io.IncrementalNewlineDecoder(codecs.getincrementaldecoder("utf-8-sig")(), True)
    pending = ""
    for chunk in chunks:
        pieces = decoder.decode(chunk).split("\n")
        pieces[0] = pending + pieces[0]
        pending = pieces.pop()
        yield from pieces
    yield from (pending + decoder.decode(b"", final=True)).split("\n")


def _events(chunks: Iterable[bytes], on_frame: Callable[[dict | str], None] | None = None,
            *, read_first_error: bool = False) -> Iterator[tuple[str, bool]]:
    data = []
    error = False
    for line in _lines(chunks):
        if not line:
            if data or error:
                yield "\n".join(data), error
                read_first_error = False
                error = False
                data.clear()
            continue
        field, _, value = line.partition(":")
        if field == "data":
            data.append(value.removeprefix(" "))
        elif field == "event" and value.strip() == "error":
            if on_frame is not None:
                on_frame("event: error")
            if not read_first_error:
                raise GatewayError
            error = True
        # Heartbeats, event IDs and retry intervals are not model output.
    if data or error:
        yield "\n".join(data), error


def _tool_delta(calls: dict, part: dict) -> None:
    index = part["index"]
    if type(index) is not int or index < 0 or part.get("type") not in (None, "function"):
        raise ValueError
    call = calls.setdefault(index, {"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
    if part.get("id") is not None:
        call["id"] += part["id"]
    function = part.get("function") or {}
    for key in ("name", "arguments"):
        if function.get(key) is not None:
            call["function"][key] += function[key]


def collect(chunks: Iterable[bytes], *, on_delta: Callable[[str], None] | None = None,
            on_frame: Callable[[dict | str], None] | None = None,
            preflight_rejection: Callable[[str], bool] | None = None) -> dict:
    """Consume choice zero only. Never pass a partial tool call to the agent."""
    result = {}
    content = []
    calls = {}
    unsupported = set()
    finish = None
    rejected = False
    for data, error in _events(chunks, on_frame, read_first_error=preflight_rejection is not None):
        if not error and data.strip() == "[DONE]":
            if on_frame is not None:
                on_frame("[DONE]")
            break
        if rejected or (error and not data.strip()):
            raise GatewayError
        if not data.strip():
            continue
        try:
            frame = json.loads(data)
        except (ValueError, RecursionError):
            if on_frame is not None:
                on_frame("[SSE 数据帧不是有效 JSON]")
            raise
        # Observe one decoded data event at a time. Never parse the network
        # stream twice, consume past [DONE], or forward metadata to on_delta.
        if on_frame is not None:
            on_frame(frame if isinstance(frame, dict) else "[SSE 数据帧格式异常]")
        if not isinstance(frame, dict):
            raise ValueError
        # Only a single explicit rejection before *any* frame may allow an
        # adaptation. Mixed, broken or interrupted streams remain ambiguous.
        if preflight_rejection is not None:
            rejected = preflight_rejection(data)
            preflight_rejection = None
            if rejected:
                continue
        if error or frame.get("error") is not None:
            raise GatewayError
        if frame.get("model"):
            result["model"] = frame["model"]
        if isinstance(frame.get("usage"), dict):
            result["usage"] = frame["usage"]
        # A final usage-only frame can follow the finish reason.
        choices = frame.get("choices", [] if isinstance(frame.get("usage"), dict) else None)
        if not isinstance(choices, list):
            raise ValueError
        for choice in choices:
            if choice.get("index", 0) != 0:
                continue
            if finish is not None:
                raise ValueError
            finish = choice.get("finish_reason") or None
            if finish is not None and not isinstance(finish, str):
                raise ValueError
            delta = choice.get("delta", {})
            if delta is None and finish is not None:
                continue
            if delta.get("role") not in (None, "assistant"):
                raise ValueError
            # Preserve rejection signals without retaining any refusal text or arguments.
            unsupported.update(field for field in ("refusal", "function_call") if delta.get(field))
            if delta.get("content") is not None:
                if not isinstance(delta["content"], str):
                    raise ValueError
                text = delta["content"]
                content.append(text)
                # Reasoning fields and partial tool calls never enter the text channel.
                if on_delta is not None and text:
                    try:
                        on_delta(text)
                    except Exception:
                        raise OutputError from None
            for part in delta.get("tool_calls") or []:
                _tool_delta(calls, part)
    else:
        # Some compatible gateways close cleanly after finish_reason without [DONE].
        if not finish and not rejected:
            raise IncompleteStream
    if rejected:
        raise PreflightRejected
    # Preserve usage even when a model spent the entire output limit on reasoning.
    if not content and not calls and finish is None:
        raise ValueError
    message = {"role": "assistant", "content": "".join(content)}
    if finish == "length":
        message.update(dict.fromkeys(unsupported, True))
    if calls:
        message["tool_calls"] = [calls[index] for index in sorted(calls)]
    result["choices"] = [{"message": message, "finish_reason": finish}]
    return result
