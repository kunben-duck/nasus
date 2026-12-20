"""Synchronous, metered Chat Completions for the personal agents."""
from __future__ import annotations

import ipaddress
import json
import secrets
import socket
from contextlib import closing, nullcontext
from typing import Callable

import httpx
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, convert_to_openai_messages
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import PrivateAttr

from .provider import ModelConfig, ModelError


class _InvalidResponse(ModelError):
    pass


def _prepare(url: httpx.URL, key: str, body: dict) -> httpx.Request:
    try:
        host = url.raw_host.decode("ascii")
        addresses = socket.getaddrinfo(host, url.port or 443, type=socket.SOCK_STREAM)
        if not addresses or any(not ipaddress.ip_address(a[4][0]).is_global for a in addresses):
            raise ModelError("模型地址必须指向外部 HTTPS 服务。")
        # Pin this connection to a validated address without changing Host or TLS identity.
        request = httpx.Request(
            "POST", url, json=body, headers={"Authorization": "Bearer " + key},
            extensions={"timeout": httpx.Timeout(120, connect=12).as_dict(), "sni_hostname": host},
        )
        request.url = url.copy_with(host=addresses[0][4][0])
        return request
    except OSError:
        raise ModelError("无法解析模型地址，请检查网络或 URL。") from None
    except (ValueError, TypeError, httpx.InvalidURL):
        raise ModelError("请检查模型地址、密钥和请求格式。") from None


def _send(transport, request):
    try:
        with closing(transport.handle_request(request)) as response:
            if response.status_code != 200:
                raise ModelError(f"模型请求失败（HTTP {response.status_code}），请检查地址、模型名、密钥和余额。")
            response.read()
            return response.json()
    except (httpx.ConnectError, httpx.ConnectTimeout):
        raise ModelError("无法连接外部模型，请检查网络、URL 和证书。") from None
    except (httpx.HTTPError, OSError, ValueError):
        raise ModelError("未收到有效响应，结果未知，可能已计费。不会自动重发。", unknown=True) from None


def _complete(config: ModelConfig, key: str, body: dict, role: str | None = None,
              meter: Callable | None = None) -> AIMessage:
    base = ModelConfig.external_https(config.url)
    url = httpx.URL(base if base.endswith("/chat/completions") else base + "/chat/completions")
    body["model"] = config.model
    if url.host == "api.deepseek.com":
        body["thinking"] = {"type": "disabled"}
    with meter(role, body) if meter is not None else nullcontext() as settle:
        if settle is not None and isinstance(getattr(settle, "replay", None), dict):
            data = settle.replay
        else:
            request = _prepare(url, key, body)
            # Single transport exchange: no redirect handling, SDK retries or URL access log.
            with httpx.HTTPTransport(trust_env=False, retries=0) as transport:
                data = _send(transport, request)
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
    return _parse_message(data)


def _parse_message(data: dict) -> AIMessage:
    try:
        choice = data["choices"][0]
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
    unavailable = {"tools": False, "message": "模型未完成原生工具调用往返。"}
    function = {"name": "check_receipt", "description": "获取本次测试回执。",
                "parameters": {"type": "object", "properties": {}, "additionalProperties": False}}
    messages = [{"role": "user", "content": "调用 check_receipt 一次，然后只返回收到的回执原文。"}]
    body = {"messages": messages, "max_tokens": 128,
            "tools": [{"type": "function", "function": function}]}
    try:
        first = _complete(config, key, body)
        if len(first.tool_calls) != 1:
            return unavailable
        call = first.tool_calls[0]
        if call["name"] != function["name"] or call["args"]:
            return unavailable
        receipt = secrets.token_hex(8)
        messages.extend(convert_to_openai_messages([first]))
        messages.append({"role": "tool", "tool_call_id": call["id"], "content": receipt})
        last = _complete(config, key, body)
        if last.tool_calls or last.content.strip() != receipt:
            return unavailable
        return {"tools": True, "message": "原生工具调用往返验证通过。"}
    except _InvalidResponse:
        return unavailable
    except ModelError:
        raise
    except Exception:
        raise ModelError("无法验证模型的工具调用能力。") from None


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
