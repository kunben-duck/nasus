"""Local decisions for complete, independent read-only API and UI contracts."""
from __future__ import annotations

import re

from . import case_quality, cycle_intent, delegate_coverage as coverage, delegate_http
from .design import Case

# A conditional flow or possible mutation needs the normal assessment even
# when a substring could be parsed as a button name.
_DEPENDENT = re.compile(
    r"如果|若|否则|除非|依赖|根据|上述|上一步|前置|仅当|或是|或者|联动|提交|保存|删除|支付|"
    r"\b(?:if|unless|depends?|afterwards|submit|save|delete|pay)\b", re.I)


def _ui(rule):
    step = coverage.ui_step(rule, min_actions=1)
    if not step or _DEPENDENT.search(step["action"]):
        return None
    draft = dict(title=rule, precondition="", steps=[step])
    ops = cycle_intent.plan(draft, "/")[1:]
    if (ops[-1]["action"] not in {"expect_text", "expect_value"}
            or any(op["action"] not in {"click", "fill", "select"} or not op["selector"] for op in ops[:-1])):
        return None
    return draft


def visible_query(cycle):
    """One named read-only query and an exact visible outcome in the authorized initial state."""
    d = cycle["delegation"]
    if (not d.get("p6") or not cycle.get("authorized") or not cycle.get("browser_authorized")
            or cycle.get("allow_writes") or cycle.get("login_required") or d.get("include_code") or d["answers"]):
        return None
    rule = d["requirement"].strip()
    quote = cycle_intent._QUOTE.pattern
    if not re.fullmatch(r"(?:" + cycle_intent.ACTION_VERBS["click"] + r")\s*(?:" + quote
                        + r")(?:按钮)?[，,]\s*页面(?:显示|展示|出现)\s*(?:" + quote + r")[。.]?", rule, re.I):
        return None
    try:
        content = _ui(rule)
        if not content:
            return None
        ops = cycle_intent.plan(content, "/")[1:]
        if (len(ops) != 2 or ops[0]["action"] != "click" or ops[1]["action"] != "expect_text"
                or ops[1]["selector"] or not ops[1]["value"]
                or not re.fullmatch(r"查询|搜索|检索|查找|查看|预览|刷新|search|find|preview|refresh",
                                    ops[0]["selector"], re.I)):
            return None
        case_quality.check_batch([Case.model_validate(content)])
    except ValueError:
        return None
    return dict(point=rule, source=rule, content=content)


def independent(cycle):
    """Use the local planner only when every line is accounted for, in original order.

    A scope note is never permission or a source of operations. A partial
    match must fall back to assessment of the complete brief.
    """
    d = cycle["delegation"]
    if (not d.get("p6") or not cycle.get("authorized") or not cycle.get("browser_authorized")
            or cycle.get("allow_writes") or cycle.get("login_required") or d.get("include_code")):
        return []
    brief = "\n".join([d["requirement"], *d["answers"]])
    if not re.search(r"^\s*GET\s+/", d["requirement"], re.I | re.M):
        return []
    rows, notes, kinds = [], list(d["answers"]), set()
    try:
        for line in d["requirement"].splitlines():
            rule = line.strip()
            if not rule:
                continue
            if coverage.scope_only(rule):
                notes.append(rule)
                continue
            if len(rule) > 2000 or len(rows) >= 50 or rule not in coverage.evidence_text(rule):
                return []
            if re.match(r"GET\s+/", rule, re.I):
                content = delegate_http.explicit_read(rule, brief, rule)
                kinds.add("http")
            else:
                content = _ui(rule)
                kinds.add("ui")
            if not content:
                return []
            rows.append(dict(point=rule, source=rule, content=content))
        if len(kinds) != 2 or not all(coverage.scope_only(note, count=len(rows)) for note in notes):
            return []
        case_quality.check_batch([Case.model_validate(row["content"]) for row in rows])
        if any(case_quality.evidence_issues(row) for row in rows):
            return []
        rules = [row["source"] for row in rows]
        if coverage.checklist(brief, rules, answers=d["answers"]) != rules:
            return []
        if not all(coverage.links(rules, rows)):
            return []
    except ValueError:
        return []
    return rows
