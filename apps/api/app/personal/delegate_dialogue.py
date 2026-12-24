"""Recognize fully specified first-turn conversations before asking a model to split them."""
from __future__ import annotations

import re

from . import case_quality, cycle_business, cycle_intent, delegate_coverage, delegate_environment
from .design import Case

# These are descriptive labels, never a source of actions. Any unrecognized
# condition, restriction or step leaves the whole brief to normal assessment.
_TOPIC = re.compile(
    r"(?:[a-zA-Z0-9_.-]{1,40}\s+)?(?:对话|会话)?(?:首次提问|首问)?(?:与|及|和)?(?:会话)?"
    r"(?:标题(?:自动)?总结|自动(?:总结|生成)标题)(?:功能)?(?:验证|测试)?")
_SUMMARY = re.compile(
    r"(?:用户在[a-zA-Z0-9_.-]{1,40}中)?(?:用户)?(?:可以|可)?(?:通过|使用)?普通对话(?:或|和|及|或者)(?:选择)?"
    r"(?P<agent>[\w-]{1,24}?)(?:Agent|智能体)(?:发起)?提问[，,](?:系统)?(?:应|需)?(?:正确|正常)?(?:响应|回答)(?:用户的?)?(?:问题)?[，,]?"
    r"(?:并)?(?:根据|基于)(?:首次提问|首问)(?:的内容)?自动(?:生成|总结)(?:会话|对话)?标题", re.I)
_HEADING = re.compile(r"(?:场景|用例|验收条件)\s*(?:[一二三四五六七八九十]+|\d+)\s*[：:]\s*([\w-]{1,24})")
_CONTEXT = re.compile(r"(?:前置条件|测试环境说明|运行条件|环境约定)(?:（仅说明运行环境，无需单独验收）)?[：:]?")
_NOTE = re.compile(
    r"(?:(?:两个场景|各场景|普通对话和(?P<peer>[\w-]{1,24}))(?:各|分别)(?:使用|用)?一个独立的新(?:会话|对话)|"
    r"每(?:个场景|条验收条件)都?从独立的新(?:会话|对话)开始|均?无历史消息|"
    r"(?:普通对话使用默认模式|起始模式为普通对话)|"
    r"(?:选择“(?P<choice>[\w-]{1,24})”只切换当前会话的Agent|(?:切换|选择)Agent(?:仍在本会话内|沿用当前新对话和默认标题))|"
    r"沿用该会话及初始标题|每个场景只提问一次|每条只提问一次|以下两条各自为一条完整的验收条件|"
    r"会话标题指当前对话顶部的标题|标题变化均?相对于发送前的默认标题|"
    r"自动生成的标题按主题关键词验收|不限定完整措辞)")
_BASELINE = re.compile(
    r"(?:(?:默认|初始)标题为|标题变化以本次提问前的|比较基准为本次发送前的默认标题)"
    r"“(新对话|新会话|新建对话|新建会话|未命名会话|未命名|New Chat)”(?:为基准)?")
_ACTION = re.compile(r"^(?:点击|单击|发送|提问|在[“\"「])")
_ASSERT = re.compile(r"^(?:(?:系统|模型)?回复|收到回复|(?:当前)?(?:会话|对话)(?:的)?标题)")


def _notes(line):
    compact = re.sub(r"“[^”]*”|\s+", lambda m: m[0] if m[0].startswith("“") else "", line)
    return re.split(r"[。；;，,]", compact.strip("。；;"))


def initial_title(requirement):
    """Only a declared, fixed placeholder may become a pre-send check."""
    for line in requirement.splitlines():
        if _ACTION.match(cycle_business._LABEL.sub("", delegate_coverage._BULLET.sub("", line))):
            break
        for clause in _notes(line):
            if match := _BASELINE.fullmatch(clause):
                return match[1]
    return None


def _row(source, heading, cycle, index):
    content = cycle_business.plan(source, "")
    if not content or len(content["steps"]) != 1:
        return None
    steps = cycle_intent.plan(content, cycle["entry_path"])
    if not cycle_business.first_turn(steps):
        return None
    targets = [op["selector"] for op in steps if op["action"] == "click"]
    if targets and (len(targets) != 2 or targets[0].casefold() not in {"agent", "智能体"}):
        return None
    if heading:
        labels = {"普通对话", "默认对话"} if not targets else {targets[-1], "智能体对话", "Agent对话"}
        if heading not in labels:
            return None
    cycle_business.validate_targets(steps, source, True, cycle["delegation"]["requirement"])
    signature = delegate_environment.submission(source, steps)
    mode = targets[-1] if targets else "普通对话"
    title = f"{mode} · 首问回复与标题 · {index}"
    content["title"] = title
    return dict(point=title, source=source, content=content), signature, mode


def contract(cycle):
    """Entire, context-checked brief or nothing. Never drop a difficult rule.

    A new session is an explicit grant. An existing session, a multi-turn
    dependency or a missing oracle needs the general planning flow.
    """
    d = cycle["delegation"]
    if (not delegate_environment.enabled(cycle) or d.get("answers") or d.get("include_code")
            or not d.get("p6") or d.get("decisions")):
        return []
    brief = d["requirement"]
    if "回复" not in brief or "标题" not in brief or len(brief) > 24000:
        return []
    groups, notes = [], []
    heading, body, outcomes = "", [], False
    required_modes = set()
    for original in brief.splitlines():
        text = original.strip()
        if not text:
            continue
        line = delegate_coverage._BULLET.sub("", text)
        if _ASSERT.match(line):
            if not body:
                return []
            outcomes = True
            body.append(original)
            continue
        if body and outcomes:
            groups.append(("\n".join(body).strip(), heading))
            body, heading, outcomes = [], "", False
        if _ACTION.match(cycle_business._LABEL.sub("", line)):
            body.append(original)
            outcomes = "回复" in cycle_intent._QUOTE.sub("", line)
            continue
        if body or heading:
            return []
        if match := _HEADING.fullmatch(text):
            heading = match[1]
            continue
        if groups:
            return []
        if match := _SUMMARY.fullmatch(re.sub(r"\s+", "", text).rstrip("。")):
            required_modes.update(("普通对话", match["agent"]))
        elif _TOPIC.fullmatch(text) or _CONTEXT.fullmatch(text):
            continue
        else:
            for clause in _notes(text):
                if note := _NOTE.fullmatch(clause):
                    if note["peer"]:
                        required_modes.update(("普通对话", note["peer"]))
                    if note["choice"]:
                        required_modes.add(note["choice"])
                elif not _BASELINE.fullmatch(clause):
                    return []
                notes.append(clause)
    if not body:
        return []
    groups.append(("\n".join(body).strip(), heading))
    if len(groups) > 50 or len({m[1] for s in notes if (m := _BASELINE.fullmatch(s))}) > 1:
        return []
    if any("两" in s for s in notes) and len(groups) != 2:
        return []
    rows, modes, submissions = [], set(), set()
    try:
        for index, (source, label) in enumerate(groups, 1):
            built = _row(source, label, cycle, index)
            if not built:
                return []
            row, signature, mode = built
            if not signature or signature in submissions or case_quality.evidence_issues(row):
                return []
            submissions.add(signature)
            modes.add(mode)
            rows.append(row)
        case_quality.check_batch([Case.model_validate(row["content"]) for row in rows])
        if not required_modes <= modes:
            return []
        sources = [r["source"] for r in rows]
        if delegate_coverage.checklist(brief, sources) != sources:
            return []
        if not all(delegate_coverage.links(sources, rows)):
            return []
    except ValueError:
        return []
    return rows
