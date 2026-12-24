"""Compile explicit, same-origin functional API examples without guessing a request."""
from __future__ import annotations

import json
import re
from urllib.parse import unquote

from . import cycle_intent, cycle_runner

# A source example and each proposed test step are parsed independently. An
# incomplete example cannot be supplemented with a path, payload or assertion
# picked by a model, inferred from code, or taken from another requirement.
_METHOD = r"(?:GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS|TRACE|CONNECT)"
_SIGNAL = re.compile(r"(?<![A-Za-z])" + _METHOD + r"\s*(?:/|https?:)", re.I)
_EXCLUDED = re.compile(
    r"不|禁止|排除|未授权|无需|拒绝|忽略|勿|仅供参考|反例|文案|仅展示|仅显示|仅作示例|"
    r"\b(?:not|never|avoid|exclude|skip|do not call|display only)\b", re.I)
_END = re.compile(r"[ \t]*(?:[；;。\r\n]|[.](?=\s|$)|$)")
_START = re.compile(
    r"(?:(?:先|然后|再|接着)?(?:调用|发送|请求|访问|执行|call |send )?\s*)"
    r"(?:(?:接口|API|HTTP)\s*[:：]?\s*)?(" + _METHOD + r")\s+"
    r"(/[^\s，,；;。{}<>#*]+|/)(?=$|[\s，,。；;])", re.I)
_BODY = re.compile(r"[\s，,]*+(?:(?:JSON\s*)?(?:请求体|请求正文|body|payload)\s*+(?:为|[:：=])?\s*)?(?=\{)", re.I)
_STATUS = re.compile(
    r"(?:时|后)?[\s，,]*+(?:->|=>|→)?\s*+(?:预期|期望|应当|应该|应)?"
    r"\s*+(?:返回|响应|returns?|responds? with|expect)?\s*+(?:HTTP\s*+)?"
    r"(?:(?:响应状态码|响应码|状态码|状态|status(?: code)?)\s*+(?:为|是|[:：=])?\s*)?"
    r"([2-4]\d\d)(?!\d)", re.I)
_FIELD = re.compile(
    r"[\s，,]*+(?:并且|且|并|and\s+)?\s*+(?:JSON\s*)?(?:字段\s*)?"
    r"([\w.-]+?)\s*(?:==?|为|等于|[:：])\s*(.+)", re.I | re.S)
_DECODER = json.JSONDecoder(object_pairs_hook=cycle_runner._object, parse_float=cycle_runner._finite,
                            parse_constant=cycle_runner._finite)
_RISK = re.compile(
    r"(?i)(?:^|[/?.&=_-])(?:delete|purge|destroy|truncate|logout|login|payment|pay|transfer|withdraw)"
    r"(?:$|[/?.&=_-])|删除|转账|支付|提现|清空")
_FORMAT = "请明确每个请求的方法、相对路径、HTTP 状态码和可选的单个 JSON 字段断言。"


class WriteDenied(ValueError):
    """A scope decision, never a clarification about the business rule."""


def _grounded(source, requirement):
    """A verbatim excerpt can still omit a prohibition or a further assertion."""
    for match in re.finditer(re.escape(source.rstrip("。.")), requirement):
        if not _END.match(requirement, match.end()):
            continue
        prefix = requirement[:match.start()].rstrip(" \t")
        if prefix.endswith("\n") and prefix.rstrip().endswith((":", "：")):
            prefix = prefix.rstrip()
        before = re.split(r"[。；;\n]", prefix)[-1]
        before = re.sub(r"(?:无需|未|不需要|无须)登录|no login required|not logged in", "", before, flags=re.I)
        if not _EXCLUDED.search(before):
            return True
    return False


def _request(text):
    text = text.strip()
    match = _START.match(text)
    if not match:
        raise ValueError(_FORMAT)
    method, path = match[1].upper(), match[2]
    rest = text[match.end():]
    body = None
    if prefix := _BODY.match(rest):
        body, end = _DECODER.raw_decode(rest, prefix.end())
        rest = rest[end:]
    return dict(method=method, path=path, body=body), rest.strip()


def _assertion(text):
    text = text.strip().removesuffix("。").removesuffix(".").rstrip()
    match = _STATUS.match(text)
    if not match:
        raise ValueError(_FORMAT)
    status = int(match[1])
    rest = text[match.end():].strip()
    if not rest:
        return dict(status=status)
    field = _FIELD.fullmatch(rest)
    if not field:
        raise ValueError(_FORMAT)
    return dict(status=status, field=field[1], expected=_DECODER.decode(field[2]))


def read_source(d, rule):
    """Remove only a positive GET sequencing clause bound to a live prerequisite.

    The condition remains in the case basis and coverage. Without a verified
    graph the normal parser must reject this prefix, including on old cycles.
    """
    match = re.fullmatch(r"(?:仅在|在)?(AC-[0-9]{3,})\s*(?:验证)?通过后[，,]\s*(GET\s+/[^\n]+)", rule)
    if not match:
        return rule
    scenarios = d.get("scenarios", [])
    if (any(s["rule"] == rule and s["status"] == "ready" and s["depends_on"] == [match[1]] for s in scenarios)
            and any(s["id"] == match[1] and s["status"] == "ready" for s in scenarios)):
        return match[2]
    return rule


def explicit_read(source: str, requirement: str, title: str) -> dict | None:
    """Draft a missing, self-contained GET example, never infer parameters or writes."""
    if not re.match(r"^GET\s+/", source, re.I):
        return None
    try:
        request, rest = _request(source)
        if request["method"] != "GET" or request["body"] is not None:
            return None
        step = dict(action="GET " + request["path"], expected=rest.strip(" ，,。."))
        content = dict(title=title, precondition="", steps=[step])
        plan(content, source, requirement=requirement)
        return content
    except (ValueError, RecursionError):
        return None


def explicit_write(source: str, requirement: str, title: str, *, allow_writes=False) -> dict | None:
    """Use one complete, literal request. Never supply a path, body or expected value."""
    if allow_writes is not True or not re.match(r"^(?:POST|PUT|PATCH)\s+/", source, re.I):
        return None
    # Omitting a conditional prefix would turn a gated mutation into an unconditional one.
    from . import delegate_coverage
    lines = delegate_coverage.evidence_text(requirement).splitlines()
    if not any(delegate_coverage._BULLET.sub("", line).strip().rstrip("。.") == source.strip().rstrip("。.")
               for line in lines):
        return None
    try:
        request, result = _request(source)
        if request["body"] is None or not result:
            return None
        action = source.strip().removesuffix(result).rstrip(" ，,")
        step = dict(action=action, expected=result.strip(" ，,。."))
        content = dict(title=title, precondition="", steps=[step])
        plan(content, source, allow_writes=allow_writes, requirement=requirement)
        return content
    except (ValueError, RecursionError):
        return None


def plan(content: dict, source: str, *, allow_writes: bool = False,
         requirement: str | None = None) -> list[dict] | None:
    """Return None for UI only. Ambiguous or mixed API examples cannot fall back to UI."""
    steps = content.get("steps", [])
    if not _SIGNAL.search(source or "") and not any(_SIGNAL.search(step["action"]) for step in steps):
        return None
    cycle_intent.ensure_safe(content)
    if not _SIGNAL.search(source or "") or len(steps) > 12:
        raise ValueError("接口用例需要需求原文依据，最多 12 个请求。")
    if requirement is not None and not _grounded(source.strip(), requirement):
        raise ValueError("请核对接口需求原文，不能省略禁止条件或额外断言。")
    records = re.split(r"[；;。\n]\s*(?=(?:然后|再|接着)?(?:调用|发送|请求|访问|执行)?\s*"
                       r"(?:(?:接口|API|HTTP)[:：]?\s*)?" + _METHOD + r"\s+)", source.strip(), flags=re.I)
    if len(records) != len(steps):
        raise ValueError("接口请求数量与需求描述不一致，请逐条核对。")
    result = []
    for index, (step, original) in enumerate(zip(steps, records), 1):
        try:
            request, rest = _request(step["action"])
            if rest:
                raise ValueError
            proposed = cycle_runner.Step(**request, **_assertion(step["expected"])).model_dump()
            request, expected = _request(original)
            actual = cycle_runner.Step(**request, **_assertion(expected)).model_dump()
        except (ValueError, RecursionError):
            # Never expose raw validator inputs in a progress event or persisted error.
            raise ValueError(f"第 {index} 步接口描述不支持自主执行。" + _FORMAT) from None
        if not cycle_runner._same(proposed, actual):
            raise ValueError(f"第 {index} 步请求或断言与本测试点的需求原文不一致。")
        path = unquote(actual["path"])
        if _RISK.search(path) or re.search(r"(?:^|/):[\w-]+", path):
            raise ValueError("接口涉及敏感操作或路径参数尚未落实，请核对测试范围。")
        if actual["method"] != "GET":
            if actual["method"] not in ("POST", "PUT", "PATCH") or actual["body"] is None:
                raise ValueError("自主接口测试仅支持 GET 和明确提供 JSON 请求体的 POST、PUT、PATCH。")
            if allow_writes is not True:
                raise WriteDenied("本次任务未授权接口写入，未发送任何请求。")
        result.append(actual)
    return result
