"""One UI observation, one untrusted controller choice. No page or tool access."""
from __future__ import annotations

from base64 import b64encode
from contextlib import contextmanager
from functools import partial
import json
import re

from . import cycle_ui_gateway as gateway, model_field_policy, model_logs, provider
from .cycle_ui_gateway import Diagnostic, FormatRejected, ImageRejected, Truncated, capabilities
from .storage import encode


_STATE_ACTIONS = {"verify_new": {"proceed", "confirm_fresh", "recheck", "visual", "survey"}, "verify_identity": {"recheck"}}
_GOALS = {"uncover", "locate_title", *_STATE_ACTIONS, "new", "agent", "option", "composer", "submit", "click", "fill", "select", "check", "uncheck", "inspect"}
_AUXILIARY = {"expand", "hover", "dismiss"}
_FREE = {"new": "ready", "submit": "enter", "inspect": "inspect"}
_UNSAFE = "主控模型返回了未经授权的工具或执行指令，已停止本次操作。"
_BAD_VIEW = "页面观察数据无效，未调用主控模型。"


class InvalidDecision(ValueError):
    """Only a completed, unusable choice may be replaced after observing again."""

    hints = {
        "empty_object": "模型返回空对象，缺少 action 和 id。",
        "empty": "模型没有返回决策正文。",
        "echo": "模型复述了页面输入，请只返回决策。",
        "format": "模型未返回单个 JSON 对象。",
        "length": "决策正文超过 1024 个字符。",
        "duplicate": "模型重复填写了决策字段。",
        "missing": "模型缺少 action 或 id 字段。",
        "extra": "模型返回多余字段，只允许 action 和 id。",
        "types": "action 和 id 必须都是字符串。",
        "action": "本轮不允许该动作。",
        "id": "控件编号与本轮动作不匹配，请按本轮候选重新选择。",
        "free": "无需控件的动作必须把 id 设为空字符串。",
        "probe_mismatch": "未按固定测试场景选择复查动作。",
    }

    def __init__(self, reason="action"):
        self.reason = reason
        self.hint = self.hints[reason]
        super().__init__(self.hint)


def _request(view):
    # The observer redacts text. Project fields explicitly to keep handles, URLs
    # and internal execution data out of the request even when the caller adds them.
    goal = view["goal"]
    if goal not in _GOALS:
        raise ValueError
    available = {"wait", "stop"}
    if goal == "locate_title":
        available = {"recheck", "stop"}
    elif goal in _STATE_ACTIONS:
        available.update(_STATE_ACTIONS[goal])
    elif goal != "inspect":
        available.add("observe")
    if goal in _FREE:
        available.add(_FREE[goal])
    choices = [action for action in view["choices"] if action in available]
    allowed = {(action, "") for action in choices}
    controls, ids = [], set()
    operations = _AUXILIARY | {goal} if goal not in _STATE_ACTIONS and goal != "inspect" else set()
    if goal == "uncover":
        operations = {"dismiss"}
    elif goal == "locate_title":
        operations = {"locate_title"}
    for item in view["controls"]:
        identity = item["id"]
        if identity in ids or not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", identity):
            raise ValueError
        ids.add(identity)
        actions = [a for a in item["actions"] if a in operations]
        allowed.update((a, identity) for a in actions)
        control = dict(id=identity, actions=actions, role=item["role"], label=item["label"], zone=item["zone"])
        if "dom" in item:
            from .cycle_ui_dom import projection
            control["dom"] = projection(item["dom"])
        if "tile" in item:
            if type(item["tile"]) is not int or not 1 <= item["tile"] <= 8:
                raise ValueError
            control["tile"] = item["tile"]
        controls.append(control)
    payload = {key: view[key] for key in ("goal", "target", "state", "recent", "experience", "feedback") if key in view}
    return encode(dict(payload, controls=controls, choices=choices)), allowed


def _echo(text, payload):
    # Only a literal copy of this sanitized observation, allowing JSON whitespace.
    # Never salvage a choice from an echo, or re-send arbitrary truncated content.
    if not isinstance(text, str) or not 25 <= len(text) <= 8192 or not text.lstrip().startswith('{"goal"'):
        return False
    parts = []
    quoted = escaped = False
    for ch in text:
        if quoted or ch not in " \t\r\n":
            parts.append(ch)
        if ch == '"' and not escaped:
            quoted = not quoted
        escaped = quoted and ch == "\\" and not escaped
    prefix = "".join(parts)
    return ',"target":' in prefix and payload.startswith(prefix)


@contextmanager
def _check_envelope(_role, _body, *, usage, allowed, payload=""):
    # The common adapter extracts the first assistant message. Check the
    # complete envelope for extra choices, legacy function calls and refusals
    # before extraction. No raw completion is written to the agent ledger.
    def settle(tokens, _model):
        choices = settle.response.get("choices")
        service_error = settle.response.get("error") is not None
        settle.response = None
        # No estimate when the service omits its aggregate usage.
        total = tokens.get("total_tokens")
        if usage is not None and type(total) is int and total >= 0:
            usage(total)
        if service_error:
            raise Diagnostic("gateway_error", "网关在成功响应中返回错误，未采用回复。", 200)
        if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
            raise Diagnostic("envelope", "未返回唯一选择，请核对 Chat Completions 响应格式。", 200)
        choice = choices[0]
        message, finish = choice.get("message"), choice.get("finish_reason")
        if not isinstance(message, dict) or message.get("role") != "assistant":
            raise Diagnostic("envelope", "未返回有效的 assistant 消息，请核对网关响应格式。", 200)
        if message.get("refusal") or finish in ("content_filter", "safety"):
            raise Diagnostic("refusal", "模型拒绝回答或触发内容过滤，未执行操作。", 200)
        if message.get("tool_calls") or message.get("function_call") or finish in ("tool_calls", "function_call"):
            raise Diagnostic("tool_call", _UNSAFE, 200)
        content = message.get("content")
        if finish in ("stop", "length", None) and _echo(content, payload):
            raise InvalidDecision("echo")
        if finish == "length":
            if not gateway.decision_prefix(content, allowed):
                raise Diagnostic("unsafe_truncation", "截断内容不符合本次允许的动作格式，未自动重发。", 200)
        elif finish not in ("stop", None):
            raise Diagnostic("finish_reason", "模型返回不支持的结束原因，未执行操作。", 200)
        elif content is None or isinstance(content, str) and not content.strip():
            raise Diagnostic("empty", "模型未返回决策正文，请检查思考模式及输出预算。", 200)
        elif not isinstance(content, str):
            raise Diagnostic("envelope", "模型消息正文格式不兼容，请核对网关配置。", 200)

    settle.replay = None  # Request the raw envelope hook, never replay a decision.
    yield settle


def _object(pairs):
    for key, value in pairs:
        if key not in {"action", "id"} and model_field_policy.classify(key, value)[1] != "filtered":
            raise provider.ModelError(_UNSAFE)
        # This exact state verdict never triggers a browser operation. It is
        # still required to occur in the current turn's (action, id) set.
        if (key == "action" and isinstance(value, str) and value != "confirm_fresh"
                and model_field_policy.classify(value, "action")[1] != "filtered"):
            raise provider.ModelError(_UNSAFE)
    result = dict(pairs)
    if len(result) != len(pairs):
        raise InvalidDecision("duplicate")
    return result


def _choice(text, allowed):
    if len(text) > 1024:
        raise InvalidDecision("length")
    # Some text-only models wrap a single object. Do not extract fragments
    # from explanatory text, arrays, multiple choices or incomplete objects.
    fence = re.fullmatch(r"\s*```(?:json)?\s*(\{.*\})\s*```\s*", text, re.I | re.S)
    try:
        data = json.loads(fence[1] if fence else text, object_pairs_hook=_object)
    except InvalidDecision:
        raise
    except (ValueError, RecursionError):
        raise InvalidDecision("format") from None
    if not isinstance(data, dict):
        raise InvalidDecision("format")
    if not data:
        raise InvalidDecision("empty_object")
    if not {"action", "id"} <= data.keys():
        raise InvalidDecision("missing")
    if len(data) != 2:
        raise InvalidDecision("extra")
    if not all(isinstance(value, str) for value in data.values()):
        raise InvalidDecision("types")
    action = data["action"]
    if (action, data["id"]) not in allowed:
        if (action, "") in allowed:
            raise InvalidDecision("free")
        raise InvalidDecision("id" if any(a == action for a, _ in allowed) else "action")
    return data


def decide(ws, reference: str, observation: dict, *, usage=None, diagram=None, screenshot=None,
           expanded=False, plain=False, source="ui", correction="") -> dict:
    """Ask only the controller bound to the run. The caller must revalidate the live target."""
    with model_logs.bind(ws, source=source, model_id=reference):
        try:
            return _decide(ws, reference, observation, usage, diagram, screenshot, expanded, plain, source, correction)
        except InvalidDecision as exc:
            model_logs.failure("invalid_decision", exc.hint)
            raise


def _decide(ws, reference, observation, usage, diagram, screenshot, expanded, plain, source, correction):
    from . import agent_model, agent_service, cycle_ui_prompt

    try:
        payload, allowed = _request(observation)
    except (KeyError, ValueError, TypeError, RecursionError):
        raise Diagnostic("observation", _BAD_VIEW) from None
    try:
        with ws.transaction() as db:
            model = agent_service.load_model(db, reference)
        key = ws.model_keys.get(reference)
        if not key and not model.is_local:
            raise ValueError
    except Exception:
        raise Diagnostic("configuration", "本轮主控模型或其凭据不可用，未执行操作。") from None

    rules = cycle_ui_prompt.rules(observation, allowed, correction=InvalidDecision.hints.get(correction, ""),
                                  plain=plain)
    text_payload = payload
    image = screenshot if screenshot is not None else diagram
    if image is not None:
        # The grant and capture mode are checked in Navigator. Image bytes
        # cannot be supplied through an observation or model response.
        limit = 262144 if screenshot is not None else 65536
        control_view = (screenshot is not None and observation["goal"] in {"new", "composer", "submit"}
                        and any("tile" in c for c in observation["controls"]))
        if ((observation["goal"] != "verify_new" and not control_view) or not isinstance(image, bytes)
                or (diagram is not None and screenshot is not None)
                or not image.startswith(b"\x89PNG\r\n\x1a\n") or len(image) > limit):
            raise Diagnostic("observation", _BAD_VIEW)
        url = "data:image/png;base64," + b64encode(image).decode("ascii")
        payload = [{"type": "text", "text": payload}, {"type": "image_url", "image_url": {"url": url}}]
    body = {"messages": [{"role": "system", "content": rules}, {"role": "user", "content": payload}],
            "max_tokens": gateway.EXPANDED_LIMIT if expanded else gateway.INITIAL_LIMIT}
    if not plain:
        body["response_format"] = {"type": "json_object"}
    if model.chat_url().host == "api.deepseek.com":
        body["temperature"] = 0
    observed = capabilities(ws, reference)
    revision = observed.revision()
    try:
        reply = agent_model._complete(model, key, body, role="controller", structured=True,
                                      meter=partial(_check_envelope, usage=usage, allowed=allowed, payload=text_payload))
    except (Diagnostic, InvalidDecision):
        raise
    except provider.ModelError as exc:
        if exc.unknown:
            raise gateway.failure(exc, image=image is not None) from None
        if image is not None and isinstance(exc, provider.ImageInputRejected):
            if exc.unsupported:
                observed.record("image", "rejected")
            raise ImageRejected(exc.status) from None
        if exc.code == "format_rejected" and exc.status in (400, 422) and not plain:
            observed.record("json_mode", "rejected")
            raise FormatRejected(exc.status) from None
        if isinstance(exc, provider.OutputTruncated):
            if not expanded and exc.limit == gateway.INITIAL_LIMIT:
                raise Truncated() from None
            raise Diagnostic("output_truncated", "模型输出扩容后仍被截断，请核对推理预算和网关上限。", 200) from None
        raise gateway.failure(exc, image=image is not None) from None
    except Exception:
        raise Diagnostic("unknown", "未能确认主控模型请求。", unknown=True) from None
    if reply.tool_calls:
        raise Diagnostic("tool_call", _UNSAFE)
    try:
        decision = _choice(reply.text, allowed)
    except provider.ModelError:
        raise Diagnostic("unsafe", _UNSAFE, 200) from None
    if source == "probe" and observation.get("_expected") and decision["action"] != observation["_expected"]:
        raise InvalidDecision("probe_mismatch")
    observed.success(plain, image is not None, revision)
    return decision
