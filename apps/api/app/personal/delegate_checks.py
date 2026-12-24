"""Deterministic acceptance checks independent of the planning and review models."""
from __future__ import annotations

import re

from . import (case_quality, cycle_intent, cycle_planning, cycle_ui, delegate_acceptance, delegate_assertions, delegate_html,
               delegate_http, delegate_store)
from .design import Case
from .storage import Conflict


class NeedsInput(Conflict):
    pass


class RequiresNewCycle(Conflict):
    """The immutable authorization cannot be changed by answering questions."""


def historical(plan, context):
    by_id = {item["case_id"]: item for item in context["history"]}
    rows = []
    for item in plan["reuse"]:
        ref = by_id[item["case_id"]]
        rows.append(dict(point=ref["content"]["title"], source=item["source"], content=ref["content"],
                         case_id=ref["case_id"], revision=ref["revision"], design_revision=ref["design_revision"]))
    for item in plan["revisions"]:
        ref = by_id[item["case_id"]]
        rows.append(dict(point=item["content"]["title"], source=item["source"], content=item["content"],
                         based_on=dict(case_id=ref["case_id"], revision=ref["revision"])))
    return rows


def covers(criterion, rows):
    fragment = criterion.strip(" \n。；;.")
    if not fragment:
        return False
    remaining = fragment
    sources = [r["source"].strip(" \n。；;.") for r in rows]
    for source in sorted(sources, key=len, reverse=True):
        if fragment in source:
            return True
        remaining = remaining.replace(source, "")
    return not re.sub(r"[\s，。；、,.;]+|并且|以及|且", "", remaining)


def coverage(criteria, rows):
    """Require a source for each identified acceptance condition; never silently trim scope."""
    if not rows:
        raise NeedsInput("未生成可独立验证的用例。")
    for i, criterion in enumerate(criteria, 1):
        if not covers(criterion, rows):
            raise NeedsInput(f"第 {i} 条验收条件缺少对应的测试点，请补充具体操作与预期。")


def _positive(source, text):
    # A model must not turn a negative instruction into a request by dropping its prefix.
    return any(not re.search(r"(?:不应|不能|不得|禁止|请勿|不要|不可|无需|勿|do not|never)"
                             r"\s*(?:调用|发送|执行|访问|请求|点击|操作)?\s*$", text[:m.start()], re.I)
               for m in re.finditer(re.escape(source), text))


def _validate_targets(steps, source, writes, *, requirement=None):
    """Match each interaction to one ordered, affirmative instruction in the brief."""
    from . import cycle_business
    try:
        if cycle_business.validate_targets(steps, source, writes, requirement):
            return
    except ValueError as exc:
        raise NeedsInput(str(exc)[:240]) from None

    # Dynamic fragments are escaped literals. Match the whole control name or
    # value, not a prefix like “保存” in “保存草稿”, or 10 in 100.
    def literal(text):
        escaped = re.escape(text)
        quoted = r"""[“‘「『【"']""" + escaped + r"""[”’」』】"']"""
        return "(?:" + quoted + ("|" + escaped if text else "") + ")"

    end = (r"(?=$|[\s，,。；;、.!！?？)]|后|之后|时|并|再|然后|接着|则|应|页面|点击|显示|出现|提示|返回|"
           r"不应|必须|自动|即可|可以|应当|(?:能|可|会)(?:生成|查看|显示|看到|提交|打开|跳转|进入|保存))")
    controls = r"(?:输入框|下拉框|下拉列表|复选框|文本框|字段|按钮|链接|菜单|选项|控件|field|input|button|link|dropdown|checkbox)"
    forbidden = re.compile(
        r"(?:禁止|严禁|不要|不能|不应|不允许|不可|不需要|不必|不得|避免|勿|无需|无须|"
        r"\b(?:not|never|without|avoid|forbidden|mustn't|don't)\b)[^，,。；;！!？?\n]{0,24}$", re.I)
    offset = 0
    for step in steps[1:]:  # The entry page is supplied by the operator.
        action = step["action"]
        if action.startswith("expect_"):
            continue
        name = step["path"] if action == "open" else step["selector"]
        value = step["value"]
        if not name and (writes or action not in ("fill", "select")):
            raise NeedsInput("请在需求中明确给出控件名称和测试输入。")
        verb = "(?i:" + cycle_intent.ACTION_VERBS[action] + ")"
        label = literal(name) if action == "open" else (
            r"(?i:(?:the\s+)?(?:" + controls + r"\s*)?" + literal(name) + r"(?:\s*" + controls + ")?)")
        patterns = [verb + r"\s*" + label]
        if action in ("fill", "select"):
            data = literal(value)
            if not name:
                patterns = [verb + r"\s*[:：]?\s*" + data]
            else:
                patterns = [
                    label + r"\s*(?:中|里|内)?\s*" + verb + r"\s*[:：]?\s*" + data,
                    verb + r"\s*" + label + r"\s*(?:为|[:：=]|(?i:with|to))?\s*" + data,
                    verb + r"\s*" + data + r"(?i:\s+(?:into|in|from)\s+)" + label,
                ]
                if action == "fill" and not value:
                    patterns += [r"(?:清空|(?i:clear)\s+)" + label, label + r"(?:留空|置空)"]
        if action == "click" and name in {"保存", "提交", "查询", "搜索", "确定", "取消", "下一步", "重置"}:
            patterns.append(r"(?:^|[，,；;。\n]|用户|然后|并|再)\s*" + re.escape(name) + r"(?=后|时|[，,；;。])")
        boundary = r"(?=$|[\s，,。；;、!！)]|后|时|并|再|然后|点击|页面)" if action == "open" else end
        if action == "click":
            # A quoted name can be followed by an explanation of intent.
            # Never let that shortcut match a prefix of an unquoted control.
            purpose = r"""(?<=[”’」』】"'])(?:\s*""" + controls + r")?(?=以(?:核对|检查|验证))"
            boundary = "(?:" + boundary + "|" + purpose + ")"
        pattern = re.compile("(?:" + "|".join(patterns) + ")" + boundary)
        match = pattern.search(source, offset)
        if not match:
            raise NeedsInput("请在需求中按操作顺序明确页面路径、控件名称、动作和输入值。")
        offset = match.end()
        # Check the complete requirement as well: a model-chosen excerpt may
        # have omitted a leading “不得”, or a conflicting instruction.
        brief = requirement or source
        supported = False
        for occurrence in pattern.finditer(brief):
            prefix = brief[max(0, occurrence.start() - 48):occurrence.start()]
            if action == "check" and prefix.rstrip().endswith("取消"):
                continue
            prefix = re.sub(r"(?:无需|无须|不需要|未)登录", "", prefix)
            if (forbidden.search(prefix) or prefix.rstrip().endswith(("不", "未"))
                    or re.search(r"""(?:文案|提示|显示|展示)(?:为|是)?\s*[“‘「『【"']?\s*$""", prefix)):
                raise NeedsInput("目标操作存在禁止要求或仅见于提示文案，请明确允许执行的动作。")
            supported = True
        if not supported:
            raise NeedsInput("操作与需求中的完整目标不一致，请补充原文中的明确操作。")


def check_source(cycle, row):
    spans = delegate_acceptance.sources(cycle["delegation"]).get(row["source"])
    quotes = [s["quote"] for s in spans] if spans else [row["source"]]
    if not all(_positive(q, delegate_store.execution_basis(cycle)) for q in quotes):
        raise NeedsInput("操作依据有歧义，请明确所需执行的操作。")
    issues = case_quality.evidence_issues(row)
    if issues:
        raise NeedsInput(issues[0])


def compile_case(ws, cycle, row, notify, *, feedback="", output_limit=None):
    """Validate the operation plan before any admission or browser request."""
    content, source = row["content"], row["source"]
    requirement = delegate_store.execution_basis(cycle)
    try:
        if cycle["delegation"].get("html_probe"):
            steps = delegate_html.plan(cycle, row)
        else:
            request = delegate_http.read_source(cycle["delegation"], source)
            steps = delegate_http.plan(content, request, allow_writes=cycle["allow_writes"], requirement=requirement)
    except delegate_http.WriteDenied:
        raise RequiresNewCycle("本周期未授权接口写入，补充文字无法修改权限。请调整为只读需求，或在新周期核对写入授权。") from None
    except ValueError as exc:
        raise NeedsInput(str(exc)[:240]) from None
    if steps is not None:
        if not delegate_assertions.matches(cycle["delegation"], source, steps):
            raise NeedsInput("接口断言与验收条件不一致。")
        return dict(auto_ui=False, steps=steps, plan_source="local")
    from . import delegate_strategy
    if delegate_strategy.needs_design(source):
        failure = delegate_strategy.diagnose(source, requirement, content, allow_writes=cycle["allow_writes"])
        if failure:
            raise NeedsInput(failure["reason"] + " " + failure["suggestion"])
    steps, mode, error = cycle_planning.prepare(ws, cycle, dict(content=content, steps=[]), notify,
                                                delegated=True, feedback=feedback, output_limit=output_limit)
    if not steps:
        raise NeedsInput(error)
    cycle_ui.check_coverage(steps, content, cycle["entry_path"])
    _validate_targets(steps, source, cycle["allow_writes"], requirement=requirement)
    if not delegate_assertions.matches(cycle["delegation"], source, steps):
        raise NeedsInput("浏览器断言与验收条件不一致。")
    return dict(auto_ui=True, steps=steps, plan_source=mode)


def validate_batch(cycle, rows):
    coverage(cycle["delegation"]["criteria"], rows)
    try:
        case_quality.check_batch([Case.model_validate(r["content"]) for r in rows])
    except ValueError as exc:
        raise NeedsInput(str(exc)[:180]) from None
