"""Bind a sequence of business operations and checkpoints to one approved browser case."""
from __future__ import annotations

import re
import unicodedata

from . import cycle_goal, cycle_intent as intent, cycle_ui


# These are labels of business operations, never candidates for automatic navigation.
_WRITE = re.compile(
    r"创建|新增|新建|添加|编辑|修改|更新|提交|保存|发布|审批|审核|批准|驳回|同意|拒绝|撤销|"
    r"确认|确定|发送|删除|移除|下单|付款|导入|"
    r"\b(?:create|new|add|edit|change|update|submit|save|publish|approve|reject|confirm|send|delete|remove)\b", re.I)
_WRITE_CLAUSE = re.compile(
    r"""(?:^|[，,；;。\n]|然后|随后|接着)\s*(?:点击|单击|按下|点按|click)?\s*[“‘「『【"']?(?:""" + _WRITE.pattern + ")", re.I)
_NAMED = re.compile(
    r"(?:创建|新增|新建|编辑|提交|保存|审批|审核|批准|驳回)(?:[\u4e00-\u9fffA-Za-z]{0,24})")
_FORBIDDEN = re.compile(
    r"不得|不能|禁止|不要|不必|无需|不可|不允许|不应|避免|勿|未授权|反例|仅供参考|仅作示例|"
    r"\b(?:not|never|avoid|without|forbidden|don't)\b", re.I)
_MISMATCH = "请按原文顺序将同一业务流程放入一条用例，逐步保留完整操作、测试数据和中间及最终预期。"
_THEN = re.compile(intent._QUOTE.pattern + r"|(?P<then>后)(?=\s*[，,]?\s*(?:页面|系统|应|显示|出现|提示|路径))")
_BOUNDARY = re.compile(intent._QUOTE.pattern + r"|(?P<end>[。\n])")


def _parts(text):
    # "点击提交后应显示…" and "点击提交，页面显示…" have the same
    # stage boundary. Literal punctuation and values remain untouched.
    split = _THEN.sub(lambda m: "，" if m.lastgroup else m[0], text)
    return list(intent._parts(split))


def _sentence(raw):
    return cycle_goal._ACTOR.sub("", cycle_goal._HEADING.sub("", raw.strip(" \t\r\n。.")))


def check_scope(requirement, rows):
    """Keep a semicolon-linked transaction together, even if the quality model clipped its criteria."""
    sources = [_sentence(row["source"]) for row in rows]
    start = 0
    for match in _BOUNDARY.finditer(requirement + "。"):
        if not match.lastgroup:
            continue
        line = _sentence(requirement[start:match.start()])
        start = match.end()
        if not _WRITE_CLAUSE.search(line):
            continue
        if sources.count(line) > 1:
            raise ValueError("同一笔写入流程被重复纳入，请合并为一条用例。")
        if ("；" in line or ";" in line) and any(source and source != line and source in line for source in sources):
            raise ValueError(_MISMATCH)


class MissingPermission(ValueError):
    """A model must not be asked to reinterpret an unauthorized business action."""


def writes(steps):
    for step in steps:
        if step["action"] == "click":
            label = unicodedata.normalize("NFKC", step["selector"])
            # A named read-only view is not the corresponding business action.
            prefix, verb, view = label.partition("审批")
            if verb and view in ("列表", "概览", "看板") and not _WRITE.search(prefix):
                continue
            if _WRITE.search(label) or _WRITE.search("".join(label.split())):
                return True
    return False


def check_writes(steps, allow_writes):
    if writes(steps) and allow_writes is not True:
        raise MissingPermission("业务流程含写入操作，请确认测试数据并在隔离环境重新授权写入。")


def _action(part):
    """A business verb names an exact UI control. It never implies another submit or confirmation."""
    part = re.sub(r"^(?:先|再|接着|随后|请)\s*", "", part)
    if _FORBIDDEN.search(intent._QUOTE.sub("", part)):
        raise ValueError("业务操作含禁止条件，请明确允许执行的操作。")
    if change := re.fullmatch(r"(?:修改|更新|将|把)(.+?)(?:修改为|改为|更新为|为|=)\s*("
                             + intent._QUOTE.pattern + ")", part):
        return [intent._op("fill", intent._name(change[1]), intent._text(change[2]))]
    if _NAMED.fullmatch(part) and not re.search(r"按钮|不可|可见|显示|出现|状态|之后|完成后|成功后|失败后", part):
        return [intent._op("click", part)]
    if not cycle_goal._UNSAFE.search(part):
        query = cycle_goal._query(part)
        if query:
            return query
    return [intent._action(part)]


def _grounded(source, requirement, steps):
    # Semicolons join checkpoints within one transaction. A cropped source must
    # not turn an intermediate state into the final acceptance condition.
    for match in re.finditer(re.escape(source.strip().rstrip("。.")), requirement):
        before = requirement[:match.start()].rstrip(" \t")
        prefix = re.split(r"[。\n]", before)[-1]
        suffix = requirement[match.end():].lstrip(" \t")
        if (not cycle_goal._ACTOR.sub("", cycle_goal._HEADING.sub("", prefix))
                and (not suffix or suffix[0] in "。\n" or re.match(r"\.(?:\s|$)", suffix))
                and not (before.endswith("\n") and before.rstrip().endswith(("：", ":"))
                         and _FORBIDDEN.search(before.rstrip().splitlines()[-1]))):
            break
    else:
        raise ValueError(_MISMATCH)
    # Also reject conflicting instructions outside the excerpt, including
    # prohibitions on a shorter action such as “不得提交” for “提交申请”.
    for clause in re.split(r"[。；;，,\n]", requirement):
        for prohibition in _FORBIDDEN.finditer(clause):
            subject = clause[prohibition.end():].strip().casefold()
            if subject.startswith(("显示", "展示", "出现", "提示")):
                continue
            for step in steps:
                if step["action"].startswith("expect_"):
                    continue
                label = (step["selector"] or step["path"]).casefold()
                if label in subject or any(verb.casefold() in subject for verb in _WRITE.findall(label)):
                    raise ValueError("需求包含冲突或禁止的业务操作，请核对后再测试。")


def plan(content, entry, allow_writes, *, source=None, requirement=None):
    """Return None for standalone P5/P6 cases. Never accept a partial model workflow."""
    rows = content["steps"]
    if len(rows) == 1 and not _WRITE.search(rows[0]["action"]) and not _WRITE_CLAUSE.search(source or ""):
        return None
    intent.ensure_safe(content)
    # Compare complete action and outcome clauses with the original instruction.
    # This keeps quoted commas and semicolons in form values intact.
    approved = []
    steps = [intent._step(0, intent._op("open", path=entry))]
    for index, row in enumerate(rows, 1):
        actions = _parts(row["action"])
        outcomes = _parts(row["expected"])
        if not actions or not outcomes:
            raise ValueError(_MISMATCH)
        approved.extend(actions + outcomes)
        previous = None
        for part in actions:
            if index == 1 and previous is None and intent._ENTRY.fullmatch(part):
                continue
            for op in _action(part):
                if op["action"] in ("fill", "select") and (
                        not op["selector"] or cycle_goal._PLACEHOLDER.fullmatch(op["value"].strip())):
                    raise ValueError("请明确表单字段和实际测试输入。")
                steps.append(intent._step(index, op))
                previous = op
        if previous is None and index > 1:
            raise ValueError(_MISMATCH)
        for outcome in outcomes:
            check = intent._expect(outcome, previous)
            if check["action"] == "expect_url" and check["path"].startswith("#/"):
                check["path"] = entry.partition("#")[0].partition("?")[0] + check["path"]
            steps.append(intent._step(index, check))
    if source is not None:
        if _parts(source) != approved:
            raise ValueError(_MISMATCH)
        _grounded(source, requirement, steps[1:])
    check_writes(steps, allow_writes)
    cycle_ui.check_coverage(steps, content, entry)
    return steps


def verify_frozen(case, allow_writes):
    """Reconstruct a workflow locally before replay or release. Never call a model here."""
    if case.get("plan_source") != "workflow":
        check_writes(case["steps"], allow_writes)
        return
    basis = case.get("basis") or None
    expected = plan(case["content"], case["entry_path"], allow_writes, source=basis, requirement=basis)
    if not expected or expected != case["steps"]:
        raise ValueError("业务步骤与已复核的原始用例不一致，请重新核对。")
