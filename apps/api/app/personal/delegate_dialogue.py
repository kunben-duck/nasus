"""Recognize fully specified first-turn conversations before asking a model to split them."""
from __future__ import annotations

import re

from . import (case_quality, cycle_business, cycle_intent, delegate_acceptance, delegate_coverage,
               delegate_environment, dialogue_titles)
from .agent_generation import InvalidResult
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
_HEADING = re.compile(r"(?:场景|用例|验收条件)\s*(?:[一二三四五六七八九十]+|\d+)"
                      r"(?:\s*[：:]\s*([\w-]{1,24}(?:\s+Agent)?)?)?")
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
_ASSERT = re.compile(r"^(?:预期(?:结果)?[：:]\s*)?(?:(?:系统|模型)?回复|收到回复|(?:当前)?(?:会话|对话)(?:的)?标题)")


def _heading(text):
    """Discard Markdown markers on heading lines only, never inside an action or literal."""
    value = re.sub(r"^#{1,6}\s+", "", text)
    if marked := re.fullmatch(r"(\*\*|__)(.+)\1[：:]?", value):
        value = marked[2].strip()
    return value


def _action(line):
    line = cycle_business._LABEL.sub("", line)
    return cycle_business.requires_fresh(line) or _ACTION.match(cycle_business._MODE.sub("", line))


def _notes(line):
    compact = re.sub(r"“[^”]*”|\s+", lambda m: m[0] if m[0].startswith("“") else "", line)
    return re.split(r"[。；;，,]", compact.strip("。；;"))


def initial_title(requirement):
    """Only a declared, fixed placeholder may become a pre-send check."""
    for line in requirement.splitlines():
        if _action(delegate_coverage._BULLET.sub("", line)):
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
    d = cycle["delegation"]
    title_check = cycle_business.first_turn(steps)
    if not title_check:
        # A title note or a later clarification may impose extra requirements.
        # Only specialize a complete, explicit new-chat instruction.
        if (not cycle_business.requires_fresh(source) or not cycle_business.reply_turn(steps)
                or d.get("answers") or "标题" in cycle_intent._QUOTE.sub("", d["requirement"])):
            return None
    mode = cycle_business.dialogue_mode(steps, heading)
    if not mode:
        return None
    cycle_business.validate_targets(steps, source, True, "\n".join([d["requirement"], *d.get("answers", [])]))
    signature = delegate_environment.submission(source, steps)
    title = f"{mode} · 首问回复{'与标题' if title_check else ''} · {index}"
    content["title"] = title
    return dict(point=title, source=source, content=content), signature, mode


def _amendments(d, words):
    """Bind every live decision, including answers captured before the current version."""
    answers = d["answers"]
    lines = [line for text in answers for line in text.splitlines() if line.strip()]
    if not lines or not all(words.values()) or initial_title(d["requirement"]) is not None:
        return None
    for item in d.get("decisions", []):
        if item.get("status") == "superseded":
            continue
        answer = item.get("answer")
        if item.get("status") != "resolved" or not answer:
            return None
        # One saved answer may cover several lines. Reused evidence still
        # has to be an exact excerpt of the brief or a submitted answer.
        if item.get("source") == "requirement" and answer in d["requirement"]:
            continue
        if not any(f"\n{answer}\n" in f"\n{text}\n" for text in answers):
            return None
    return dialogue_titles.bind(lines, words)


def _amended(cycle, rows, modes):
    """Apply only complete, mode-specific title changes. Never discard an unknown answer."""
    if len(set(modes)) != len(rows):
        return []
    words = {mode: dialogue_titles.keyword(row["content"]["steps"][0]["expected"])
             for mode, row in zip(modes, rows)}
    bound = _amendments(cycle["delegation"], words)
    if not bound:
        return []
    result = []
    for i, (mode, row) in enumerate(zip(modes, rows), 1):
        source = "\n".join([row["source"], *bound[mode]])
        revised = _row(source, mode, cycle, i)
        if not revised or case_quality.evidence_issues(revised[0]):
            return []
        result.append(revised[0])
    return result


def contract(cycle):
    """Entire, context-checked brief or nothing. Never drop a difficult rule.

    A new session is an explicit grant. An existing session, a multi-turn
    dependency or a missing oracle needs the general planning flow.
    """
    return _parse(cycle) if delegate_environment.enabled(cycle) else []


def pending_rules(cycle):
    """Recognize independent first turns without granting or publishing any actions."""
    if (not cycle.get("authorized") or not cycle.get("browser_authorized")
            or "ui-automation" not in cycle.get("_skills", {}) or cycle.get("prepare_sessions")
            or cycle["delegation"].get("answers")):
        return []
    rows = _parse(cycle)
    # A single interaction may use the current page unless it explicitly
    # requests a new conversation.
    if len(rows) > 1 or any(cycle_business.requires_fresh(r["source"]) for r in rows):
        return [r["source"] for r in rows]
    return []


def _parse(cycle):
    d = cycle["delegation"]
    if (not d.get("p6") or d.get("pending_decisions")
            or (d.get("decisions") and not d.get("answers"))):
        return []
    brief = d["requirement"]
    if "回复" not in brief or len(brief) > 24000:
        return []
    groups, notes = [], []
    heading, body, outcomes = None, [], False
    required_modes = set()
    for original in brief.splitlines():
        text = original.strip()
        if not text:
            continue
        line = delegate_coverage._BULLET.sub("", text)
        if (_ASSERT.match(line) or re.fullmatch(r"预期(?:结果)?[：:]", line)
                or cycle_business.NONEMPTY_REPLY.fullmatch(line.rstrip("。"))):
            if not body:
                return []
            outcomes = True
            body.append(original)
            continue
        if body and outcomes:
            groups.append(("\n".join(body).strip(), heading or ""))
            heading, body, outcomes = None, [], False
        if _action(line) or (body and re.match(r"^(?:再)?选择", line)):
            body.append(original)
            outcomes = "回复" in cycle_intent._QUOTE.sub("", line)
            continue
        if body or heading is not None:
            return []
        label = _heading(text)
        if not groups and (_TOPIC.fullmatch(label) or _CONTEXT.fullmatch(label)
                           or label in {"验收条件", "验收条件：", "验收条件:"}):
            continue
        if match := _HEADING.fullmatch(label):
            heading = match[1] or ""
            continue
        if re.fullmatch(cycle_business._MODE_NAME + r"[：:]?", label):
            heading = label.rstrip("：:")
            continue
        if groups:
            return []
        if match := _SUMMARY.fullmatch(re.sub(r"\s+", "", text).rstrip("。")):
            required_modes.update(("普通对话", match["agent"]))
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
    groups.append(("\n".join(body).strip(), heading or ""))
    if len(groups) > 50 or len({m[1] for s in notes if (m := _BASELINE.fullmatch(s))}) > 1:
        return []
    if any("两" in s for s in notes) and len(groups) != 2:
        return []
    rows, modes, submissions = [], [], set()
    try:
        for index, (source, label) in enumerate(groups, 1):
            built = _row(source, label, cycle, index)
            if not built:
                return []
            row, signature, mode = built
            if not signature or signature in submissions or case_quality.evidence_issues(row):
                return []
            submissions.add(signature)
            modes.append(mode)
            rows.append(row)
        case_quality.check_batch([Case.model_validate(row["content"]) for row in rows])
        if not required_modes <= set(modes):
            return []
        sources = [r["source"] for r in rows]
        if delegate_coverage.checklist(brief, sources) != sources:
            return []
        if answers := d.get("answers"):
            rows = _amended(cycle, rows, modes)
            if not rows:
                return []
            sources = [r["source"] for r in rows]
            full = "\n".join([brief, *answers])
            if delegate_coverage.checklist(full, sources, answers=answers) != sources:
                return []
            delegate_acceptance.bound_turns(full, answers, sources)
        if not all(delegate_coverage.links(sources, rows)):
            return []
    except (ValueError, InvalidResult):
        return []
    return rows


def grouped_evidence(d, brief):
    """Reattach a shared title amendment split off as an actionless AC.

    Keep existing action IDs and every original quote. A new rule may join
    only the turn(s) the title binder explicitly identifies. Never merge an
    unrelated result, renumber a surviving turn or discard a scoped decision.
    """
    if (not d.get("answers") or d.get("questions") or d.get("pending_decisions")
            or d.get("deferred_criteria") or "标题" not in brief or "回复" not in brief):
        return None
    cards = d["acceptance"]
    turns, words, extra = [], {}, []
    for card in cards:
        spans = [s for s in card["evidence"] if s["source"] == "需求原文"]
        if not spans:
            extra.append(card)
            continue
        if extra:
            return None
        source = delegate_acceptance.basis(brief, spans)
        content = cycle_business.plan(source, "")
        if not content or len(content["steps"]) != 1:
            return None
        steps = cycle_intent.plan(content, "/")
        mode = cycle_business.dialogue_mode(steps, "")
        if not mode or mode in words or not cycle_business.first_turn(steps):
            return None
        words[mode] = dialogue_titles.keyword(content["steps"][0]["expected"])
        turns.append((mode, card, spans))
    if not turns or not (bound := _amendments(d, words)):
        return None
    orphan_ids = {c["id"] for c in extra}
    if any(orphan_ids.intersection(dec.get("criteria", [])) for dec in d.get("decisions", [])):
        return None
    rules, merged = [], []
    for mode, card, original in turns:
        quotes = [s["quote"] for s in original] + bound[mode]
        spans = delegate_acceptance._spans(brief, quotes, d["answers"])
        if ([s["quote"] for s in spans] != quotes or spans[:len(original)] != original
                or any(s not in spans for s in card["evidence"])
                or any(s not in spans for c in extra for s in c["evidence"])):
            return None
        rule = delegate_acceptance.basis(brief, spans)
        revised = cycle_business.plan(rule, "")
        if not revised or not any(op["action"] == "expect_topic" for op in cycle_intent.plan(revised, "/")):
            return None
        rules.append(rule)
        merged.append(dict(card, evidence=spans,
                           statement=rule if card["status"] == "fallback" else card["statement"]))
    if rules != d["criteria"] and delegate_coverage.checklist(brief, rules, answers=d["answers"]) == rules:
        return rules, merged
