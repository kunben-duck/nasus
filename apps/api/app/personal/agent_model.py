"""Synchronous, metered Chat Completions for the personal agents."""
from __future__ import annotations

import json
import secrets
from contextlib import nullcontext
from typing import Callable

import httpx
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, convert_to_openai_messages
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import PrivateAttr

from . import node_output, provider
from .provider import ModelConfig, ModelError

_PROBE_MAX_TOKENS = 1024


class _InvalidResponse(ModelError):
    pass


def post_chat(url: httpx.URL, key: str, body: dict):
    """The HTTP adapter streams text while the graph receives one validated message."""
    if body["stream"]:
        return provider.post_chat(url, key, body, on_delta=node_output.delta)
    return provider.post_chat(url, key, body)


def _complete(config: ModelConfig, key: str, body: dict, role: str | None = None,
              meter: Callable | None = None, *, structured: bool = False) -> AIMessage:
    # A controller may enforce structured output locally after a gateway
    # explicitly rejects response_format. Its JSON must never be streamed.
    structured = structured or "response_format" in body
    url = config.chat_url()
    body["model"] = config.model
    body["stream"] = False
    if url.host == "api.deepseek.com":
        body["thinking"] = {"type": "disabled"}
    with meter(role, body) if meter is not None else nullcontext() as settle:
        if settle is not None and isinstance(getattr(settle, "replay", None), dict):
            data = settle.replay
        else:
            # Keep transport options out of the ledger fingerprint. A settled
            # non-streamed response can also satisfy this call after a restart.
            if role == "generator":
                # A generation node may stream counters, never its raw JSON.
                live = node_output.wants_stream(structured=True)
            else:
                live = (role in ("controller", "analyst") and not structured
                        and node_output.wants_stream())
            data = post_chat(url, key, body | {"stream": True} if live else body)
            if not isinstance(data, dict):
                raise ModelError("模型返回格式无效，结果未知，可能已计费。", unknown=True)
            usage = data.get("usage")
            served = data.get("model")
            if settle is not None:
                if hasattr(settle, "replay"):
                    settle.response = data
                settle({k: usage[k] for k in ("prompt_tokens", "completion_tokens", "total_tokens")
                        if isinstance(usage, dict) and type(usage.get(k)) is int and usage[k] >= 0},
                       served if isinstance(served, str) and served else config.model)
    return _parse_message(data, output_limit=body.get("max_tokens") if structured else None)


def _safe_partial(message):
    # Even when a gateway marks a tool call or hidden output as truncated,
    # it must not trigger another automatic request.
    if (not isinstance(message, dict) or message.get("role") != "assistant"
            or message.get("tool_calls") or message.get("function_call") or message.get("refusal")):
        return False
    content = message.get("content")
    if content is None:
        return True
    if not isinstance(content, str):
        return False
    try:
        values = json.loads(content, object_pairs_hook=lambda pairs: [v for _, v in pairs])
    except (ValueError, RecursionError):
        values = content
    try:
        return json.loads(node_output.safe_json(values)) == values
    except (ValueError, RecursionError):
        return False


def _parse_message(data: dict, *, output_limit=None) -> AIMessage:
    try:
        choice = data["choices"][0]
        if choice.get("finish_reason") == "length":
            if output_limit and _safe_partial(choice.get("message")):
                usage = data.get("usage")
                used = usage.get("completion_tokens") if isinstance(usage, dict) else None
                raise provider.OutputTruncated(output_limit, used if type(used) is int and used >= 0 else None)
            if output_limit:
                raise _InvalidResponse("模型输出被截断且消息格式或内容校验未通过，未自动重试。")
            raise _InvalidResponse("模型输出被截断，请检查模型和网关的输出限制。")
        if choice.get("finish_reason") not in ("stop", "tool_calls", None):
            raise ValueError
        message = choice["message"]
        content = message.get("content")
        if content is None:
            content = ""
        if message.get("role") != "assistant" or not isinstance(content, str):
            raise ValueError
        calls = []
        for item in message.get("tool_calls") or []:
            fn = item["function"]
            args = json.loads(fn["arguments"])
            if (item["type"] != "function" or not isinstance(args, dict)
                    or not isinstance(item["id"], str) or not item["id"]
                    or not isinstance(fn["name"], str) or not fn["name"]):
                raise ValueError
            calls.append({"id": item["id"], "name": fn["name"], "args": args})
        if len({call["id"] for call in calls}) != len(calls):
            raise ValueError
        if not calls and (not content.strip() or choice.get("finish_reason") == "tool_calls"):
            raise ValueError
        return AIMessage(content=content, tool_calls=calls)
    except (ValueError, TypeError, KeyError, IndexError, AttributeError):
        raise _InvalidResponse("外部模型回复不完整或工具调用格式无效。") from None


def probe(config: ModelConfig, key: str) -> dict:
    """One native call/result exchange, without workspace tools or conversation state."""
    stage = "第一轮"

    def unavailable(reason: str) -> dict:
        return {"tools": False, "message": f"{stage}失败，{reason}"}

    function = {"name": "check_receipt", "description": "获取本次测试回执。",
                "parameters": {"type": "object", "properties": {}, "additionalProperties": False}}
    messages = [{"role": "user", "content": "调用 check_receipt 一次，然后只返回收到的回执原文。"}]
    try:
        first = _complete(config, key, {
            "messages": messages, "max_tokens": _PROBE_MAX_TOKENS,
            "tools": [{"type": "function", "function": function}],
        })
        if not first.tool_calls:
            return unavailable("未收到原生工具调用，请确认模型和网关支持 tool_calls。")
        if len(first.tool_calls) != 1:
            return unavailable("模型请求了多个工具调用，应只调用一次 check_receipt。")
        call = first.tool_calls[0]
        if call["name"] != function["name"] or call["args"]:
            return unavailable("工具名称或参数不符，应无参数调用 check_receipt。")

        stage = "第二轮"
        receipt = secrets.token_hex(8)
        # Keep the call/result history without offering tools again.
        history = [*messages, *convert_to_openai_messages([first]),
                   {"role": "tool", "tool_call_id": call["id"], "content": receipt}]
        last = _complete(config, key, {"messages": history, "max_tokens": _PROBE_MAX_TOKENS})
        if last.tool_calls:
            return unavailable("模型再次请求调用工具，应直接返回回执。")
        if receipt not in last.content:
            return unavailable("模型的最终回答未包含本次完整回执，请检查工具结果是否传递给模型。")
        return {"tools": True, "message": "原生工具调用往返验证通过。"}
    except _InvalidResponse as exc:
        return unavailable(str(exc))
    except ModelError as exc:
        raise ModelError(f"工具调用测试{stage}失败，{exc}", unknown=exc.unknown) from None
    except Exception:
        raise ModelError(f"工具调用测试{stage}失败，无法验证模型的工具调用能力。") from None


class PersonalChatModel(BaseChatModel):
    """Keep credentials and application callbacks out of traces and graph state."""

    _config: ModelConfig = PrivateAttr()
    _resolve_key: Callable[[str], str] = PrivateAttr()
    _role: str = PrivateAttr()
    _meter: Callable = PrivateAttr()

    def __init__(self, config: ModelConfig, resolve_key: Callable[[str], str], role: str, meter: Callable):
        super().__init__(cache=False, disable_streaming=True, verbose=False)
        self._config, self._resolve_key, self._role, self._meter = config, resolve_key, role, meter

    @property
    def _llm_type(self):
        return "nasus-personal"

    def _get_ls_params(self, **kwargs):
        return {"ls_provider": self._llm_type, "ls_model_type": "chat"}

    def bind_tools(self, tools, *, tool_choice=None, **kwargs):
        return self.bind(tools=[convert_to_openai_tool(t) for t in tools], tool_choice=tool_choice)

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        body = {"messages": convert_to_openai_messages(messages), "max_tokens": 4096}
        if kwargs.get("tools"):
            body["tools"] = kwargs["tools"]
            if kwargs.get("tool_choice"):
                body["tool_choice"] = kwargs["tool_choice"]
        message = _complete(self._config, self._resolve_key(self._role), body, self._role, self._meter)
        return ChatResult(generations=[ChatGeneration(message=message)])
