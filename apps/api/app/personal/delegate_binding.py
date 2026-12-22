"""Tie planning and case admission to verified spans, never to model paraphrases."""
from __future__ import annotations

import re

from . import case_quality, delegate_evidence


_ID = re.compile(r"AC-[0-9]{3}")
_MARKER = r"(?im:^[ \t]*(?:【(?:When|Then)】|(?:When|Then)[:：]))"
_SEPARATORS = r"[\s，,。；;、]|并且|以及|且|\.(?!\d)|" + _MARKER
_GAP = re.compile(r"(?:" + _SEPARATORS + r"|返回|预期)*")
_UNUSED = re.compile(r"(?:" + _SEPARATORS + r")*")


def _verified(item, requirement):
    """Enforce the same final decision at planning, case binding and sign-off."""
    mode, description = item.get("verification"), item.get("description")
    if not isinstance(description, str) or not description.strip():
        return False
    # Older literal matches have no verdict. Never let a stale decision or
    # incomplete correction record turn an unresolved conflict into a pass.
    if item.get("verdict", "supported") != "supported" or item.get("issue_kind") or item.get("relink"):
        return False
    fallback = item.get("fallback", False)
    if type(fallback) is not bool or (fallback and mode != "exact"):
        return False
    if fallback or "original_description" in item or "correction_reason" in item:
        if any(not isinstance(item.get(k), str) or not item[k].strip()
               for k in ("original_description", "correction_reason")):
            return False
    if mode == "semantic":
        return item.get("verdict") == "supported"
    if len(item["evidence"]) != 1:
        return False
    span = item["evidence"][0]
    if mode == "exact":
        return description == span["text"] and (not fallback or delegate_evidence.can_restore(requirement, span))
    return mode == "normalized" and delegate_evidence.normalized_match(description, span["text"])


def _ranges(acceptance, requirement):
    """Recheck the persisted offsets against this precise requirement revision."""
    if not isinstance(acceptance, list) or not acceptance:
        raise ValueError("未提供已核验的验收条件。")
    result = {}
    for item in acceptance:
        key = item.get("id") if isinstance(item, dict) else None
        if (not isinstance(key, str) or not _ID.fullmatch(key) or key in result
                or not isinstance(item.get("evidence"), list) or not item["evidence"]):
            raise ValueError("验收条件编号、原文证据或核验结果无效，请重新评估。")
        spans = result[key] = []
        for part in item["evidence"]:
            if not isinstance(part, dict):
                raise ValueError(f"{key} 的原文证据无效，请重新核对。")
            start, end, text = part.get("start"), part.get("end"), part.get("text")
            if (type(start) is not int or type(end) is not int or not 0 <= start < end <= len(requirement)
                    or (spans and start < spans[-1][1]) or requirement[start:end] != text
                    or not case_quality.quoted(text, requirement)):
                raise ValueError(f"{key} 的原文位置、顺序或否定条件不一致，请重新核对。")
            spans.append((start, end))
        if not _verified(item, requirement):
            raise ValueError(f"{key} 的验收条件、复核结论或纠错记录与原文证据不一致。")
    return result


def _missing(requirement, start, end, spans, gap=_GAP):
    """Count coverage by position. A repeated phrase elsewhere cannot fill this interval."""
    cursor = start
    for left, right in spans:
        if right <= cursor or left >= end:
            continue
        if left > cursor and not gap.fullmatch(requirement, cursor, left):
            return True
        cursor = max(cursor, right)
        if cursor >= end:
            return False
    return not gap.fullmatch(requirement, cursor, end)


def retain(requirement, acceptance, required):
    """A revision cannot discard an earlier verified span or an explicit review gap."""
    spans = sorted((p["start"], p["end"]) for c in acceptance for p in c["evidence"])
    for start, end in required:
        if _missing(requirement, start, end, spans):
            raise ValueError(f"重新评估遗漏了第 {start + 1} 至 {end} 字的需求，请补全原文证据。")


def resolve_references(acceptance, requirement, items):
    """Expand a reference only to one contiguous, verbatim slice of user input."""
    ranges = _ranges(acceptance, requirement)
    for item in items:
        if not _ID.fullmatch(item.source):
            continue
        key = item.source
        if key not in ranges:
            raise ValueError("测试点引用了未核验的验收条件编号。")
        spans = ranges[key]
        start, end = spans[0][0], spans[-1][1]
        if end - start > 2000 or _missing(requirement, start, end, spans):
            raise ValueError(f"{key} 的证据之间包含其他内容，请为独立场景分别引用连续原文，不能拼接操作。")
        item.source = requirement[start:end]


def query_text(row, requirement):
    """Strip only line-leading BDD labels when compiling a verified read-only goal.

    Keep the complete brief for conflict checks. Never strip a Given condition,
    combine non-adjacent instructions or change the stored source.
    """
    source = row["source"]
    if not row.get("criterion_ids") or not re.search(_MARKER, source):
        return source, requirement
    plain = re.sub(_MARKER, "", source).strip()
    brief = re.sub(_MARKER, "", requirement)
    if not plain or brief.count(plain) != 1:
        raise ValueError("场景标记后的业务目标无法唯一定位，请核对原文。")
    return plain, brief


def bind(acceptance, requirement, rows):
    """Join each row to every covered criterion and require coverage of every quote."""
    ranges = _ranges(acceptance, requirement)
    spans = sorted(span for group in ranges.values() for span in group)
    selected = []
    links = []
    for index, row in enumerate(rows, 1):
        source = row.get("source")
        if not isinstance(source, str) or not case_quality.quoted(source, requirement):
            raise ValueError(f"第 {index} 个测试点缺少可定位的原文或遗漏否定条件。")
        # A short repeated result like “已发货” may refer to different actions.
        # Require a unique complete excerpt rather than guessing which one.
        start = requirement.index(source)
        end = start + len(source)
        if requirement.find(source, start + 1) != -1:
            raise ValueError(f"第 {index} 个测试点的依据有多处匹配，请引用含场景和预期的唯一原文。")
        ids = [key for key, group in ranges.items()
               if any(start < right and end > left and not _UNUSED.fullmatch(
                   requirement, max(start, left), min(end, right)) for left, right in group)]
        if not ids or _missing(requirement, start, end, spans):
            raise ValueError(f"第 {index} 个测试点超出已核验的验收依据，请逐个场景核对原文。")
        selected.append((start, end))
        links.append(ids)
    selected.sort()
    for key, group in ranges.items():
        for number, (start, end) in enumerate(group, 1):
            if _missing(requirement, start, end, selected, gap=_UNUSED):
                raise ValueError(f"{key} 第 {number} 段原文缺少对应测试点，请完整覆盖操作和预期。")
    for row, ids in zip(rows, links, strict=True):
        row["criterion_ids"] = ids
