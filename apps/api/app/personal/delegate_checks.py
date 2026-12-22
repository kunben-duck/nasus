"""Deterministic acceptance checks independent of the planning and review models."""
from __future__ import annotations

import re

from . import (case_quality, cycle_goal, cycle_planning, cycle_ui, cycle_workflow,
               delegate_binding, delegate_http, delegate_store)
from .design import Case
from .storage import Conflict


class NeedsInput(Conflict):
    pass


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


def coverage(criteria, rows):
    """Require a source for each identified acceptance condition; never silently trim scope."""
    if not 1 <= len(rows) <= 50:
        raise NeedsInput("请将需求拆分为每次 1 至 50 条可独立验证的用例。")
    sources = [r["source"].strip(" \n。；;.") for r in rows]
    for i, criterion in enumerate(criteria, 1):
        fragment = criterion.strip(" \n。；;.")
        remaining = fragment
        for source in sorted(sources, key=len, reverse=True):
            if fragment in source:
                remaining = ""
                break
            remaining = remaining.replace(source, "")
        if not fragment or re.sub(r"[\s，。；、,.；;]+|并且|以及|且", "", remaining):
            raise NeedsInput(f"第 {i} 条验收条件缺少对应的测试点，请补充具体操作与预期。")


def check_plan_coverage(cycle, rows):
    """Verify plan and draft coverage independently, including reused and revised cases."""
    data = cycle["delegation"]
    if "acceptance" not in data:
        return coverage(data["criteria"], rows)
    if not 1 <= len(rows) <= 50:
        raise NeedsInput("请将需求拆分为每次 1 至 50 条可独立验证的用例。")
    try:
        delegate_binding.bind(data["acceptance"], delegate_store.requirement(cycle), rows)
    except ValueError as exc:
        raise NeedsInput(str(exc)) from None


def _positive(source, text):
    # A model must not turn a negative instruction into a request by dropping its prefix.
    return any(not re.search(r"(?:不应|不能|不得|禁止|请勿|不要|不可|无需|勿|do not|never)"
                             r"\s*(?:调用|发送|执行|访问|请求|点击|操作)?\s*$", text[:m.start()], re.I)
               for m in re.finditer(re.escape(source), text))


def _validate_targets(steps, source, writes, *, requirement=None):
    """Match each interaction to one ordered, affirmative instruction in the brief."""
    # Dynamic fragments are escaped literals. Match the whole control name or
    # value, not a prefix like “保存” in “保存草稿”, or 10 in 100.
    def literal(text):
        escaped = re.escape(text)
        quoted = r"""[“‘「『【"']""" + escaped + r"""[”’」』】"']"""
        return "(?:" + quoted + ("|" + escaped if text else "") + ")"

    end = (r"(?=$|[\s，,。；;、.!！?？)]|后|之后|时|并|再|然后|接着|则|应|页面|点击|显示|出现|提示|返回|"
           r"不应|必须|自动|即可|可以|应当|(?:能|可|会)(?:生成|查看|显示|看到|提交|打开|跳转|进入|保存))")
    controls = r"(?:输入框|下拉框|下拉列表|复选框|文本框|字段|按钮|链接|菜单|选项|控件|field|input|button|link|dropdown|checkbox)"
    verbs = {
        "open": r"访问|打开|进入|跳转到|\b(?:go to|visit|open)\b",
        "click": r"点击进入|点击|单击|点按|按下|打开|进入|轻触|点选|按一下|\b(?:click(?: on)?|press|tap|hit)\b",
        "check": r"勾选|选中|打勾|勾上|\b(?:check|tick)\b",
        "uncheck": r"取消勾选|取消选中|去掉勾|去勾|\b(?:uncheck|untick)\b",
        "fill": r"填写|填入|输入(?!框)|设置|录入|键入|写入|\b(?:enter|type|fill(?: in)?|set|write)\b",
        "select": r"选择|选取|挑选|\b(?:select|choose|pick)\b",
    }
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
        verb = "(?i:" + verbs[action] + ")"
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
    if not _positive(row["source"], delegate_store.requirement(cycle)):
        raise NeedsInput("操作依据有歧义，请明确所需执行的操作。")
    issues = case_quality.evidence_issues(row)
    if issues:
        raise NeedsInput(issues[0])


def compile_case(ws, cycle, row, notify):
    """Validate the operation plan before any admission or browser request."""
    content, source = row["content"], row["source"]
    requirement = delegate_store.requirement(cycle)
    try:
        steps = delegate_http.plan(content, source, allow_writes=cycle["allow_writes"], requirement=requirement)
    except ValueError as exc:
        raise NeedsInput(str(exc)[:240]) from None
    if steps is not None:
        return dict(auto_ui=False, steps=steps, plan_source="local")
    if cycle.get("explore"):
        try:
            stages = cycle_workflow.plan(content, cycle["entry_path"], cycle["allow_writes"],
                                         source=source, requirement=requirement)
            if stages:
                notify(f"已核对 {len(content['steps'])} 个业务阶段的原始操作、写入授权和逐步预期。每个阶段核验后再继续。")
                return dict(auto_ui=True, steps=stages, plan_source="workflow")
            goal, brief = delegate_binding.query_text(row, requirement)
            steps = cycle_goal.plan(content, goal, brief, cycle["entry_path"])
        except ValueError as exc:
            raise NeedsInput(str(exc)[:200]) from None
        if steps:
            notify("已核对业务目标、测试数据与全部原文预期。执行时依据可见入口规划路径。")
            return dict(auto_ui=True, steps=steps, plan_source="goal")
    steps, mode, error = cycle_planning.prepare(ws, cycle, dict(content=content, steps=[]), notify)
    if not steps:
        if "模型" in error or "计费" in error:
            raise Conflict(error)
        raise NeedsInput(error)
    cycle_ui.check_coverage(steps, content, cycle["entry_path"])
    _validate_targets(steps, source, cycle["allow_writes"], requirement=requirement)
    return dict(auto_ui=True, steps=steps, plan_source=mode)


def validate_batch(cycle, rows):
    check_plan_coverage(cycle, rows)
    try:
        if cycle.get("explore"):
            cycle_workflow.check_scope(delegate_store.requirement(cycle), rows)
        case_quality.check_batch([Case.model_validate(r["content"]) for r in rows])
    except ValueError as exc:
        raise NeedsInput(str(exc)[:180]) from None
