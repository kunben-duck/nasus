"""P7 acceptance records. A description can be paraphrased. An execution basis cannot."""
from __future__ import annotations

from . import case_quality, delegate_coverage as coverage, delegate_evidence as evidence
from .agent_generation import InvalidResult


def basis(brief, spans):
    """Keep punctuation between adjacent excerpts, never silently include other sentences."""
    parts = []
    prior = None
    for span in spans:
        if prior:
            gap = brief[prior["end"]:span["start"]]
            adjacent = prior["source"] == span["source"] and not gap.strip(" ，,、。；;.\t\n\r")
            parts.append(gap if adjacent else "\n")
        parts.append(span["quote"])
        prior = span
    return "".join(parts)


def _spans(brief, quotes, answers):
    spans = []
    for quote in dict.fromkeys(quotes):
        # Matching the result of a later scenario must not bind it to an
        # identical sentence in an earlier one. Prefer original reading order.
        after = spans[-1]["end"] if spans else 0
        span = evidence.locate(brief, quote, answers=answers, after=after)
        if not span and after:
            span = evidence.locate(brief, quote, answers=answers)
        if span and span not in spans:
            spans.append(span)
    spans.sort(key=lambda row: row["start"])
    # Reject ambiguous overlaps before constructing any composite basis.
    if any(a["end"] > b["start"] for a, b in zip(spans, spans[1:])):
        return []
    return spans


def _record(statement, spans, status="verified", reason="与需求原文一致。"):
    return dict(statement=statement, evidence=spans, status=status, reason=reason)


def prepare(brief, proposed, answers, *, retry):
    """Return locally grounded records and a separate queue of independent review jobs."""
    records, review, missing = [], [], []
    for i, raw in enumerate(proposed, 1):
        identity = f"AC-{i:03d}"
        legacy = isinstance(raw, str)
        statement = raw if legacy else raw["statement"]
        quotes = [raw] if legacy else raw["evidence"] or [statement]
        spans = _spans(brief, quotes, answers)
        if len(spans) != len(set(quotes)):
            if any(q in brief and q not in coverage.evidence_text(brief) for q in quotes):
                raise InvalidResult("验收条件引用了背景、示例或范围外说明，请仅摘录本轮需要验证的原文。")
            spans = _spans(brief, [statement], answers) or []
        if not spans:
            missing.append(identity)
        direct = legacy and spans and statement == spans[0]["quote"]
        record = _record(statement, spans)
        if not direct:
            if legacy and spans and not evidence.anchors_changed(statement, [spans[0]["quote"]]):
                record["reason"] = "已校正排版差异并定位原文。"
            else:
                if not spans:
                    record["evidence"] = sorted(evidence.candidates(brief, statement, answers=answers),
                                                key=lambda row: row["start"])
                    record["suggested"] = True
                review.append(identity)
        records.append(dict(id=identity, **record))
    if missing and retry:
        raise InvalidResult("、".join(missing[:12]) + " 的证据未定位。请分别返回 statement 和 evidence 数组，"
                            "逐段复制原文，保留否定、数值和操作，不得将转述当作引文。")
    return records, review


def bound_turns(brief, answers, rules):
    """Bind a locally compiled turn to its original instruction and exact answer lines."""
    records = []
    for i, rule in enumerate(rules, 1):
        lines = rule.splitlines()
        spans = _spans(brief, lines, answers)
        if (len(spans) != len(lines) or [s["quote"] for s in spans] != lines
                or basis(brief, spans) != rule or spans[0]["source"] != "需求原文"
                or spans[-1]["source"] == "需求原文"):
            raise InvalidResult("首问操作与标题补充未能逐段绑定原文。")
        record = _record(rule, spans, "fallback", "按逐项补充核验标题主题，保留原文记录，原指定关键词不再必需。")
        records.append(dict(id=f"AC-{i:03d}", **record))
    return records


def items(records, ids):
    return [dict(id=r["id"], statement=r["statement"], evidence=[span["quote"] for span in r["evidence"]],
                 candidates_only=r.get("suggested", False)) for r in records if r["id"] in ids]


def fallback(brief, answers):
    """Reconstruct explicit obligations only. Never manufacture an expected result."""
    rules = coverage.checklist(brief, [], answers=answers)
    if not rules:
        return None
    return dict(summary="已从需求原文恢复可观察的验收项，仍需逐项核对操作、预期与覆盖。",
                criteria=rules, risks=[], questions=[])


def decide(brief, answers, record, decision):
    """A reviewer can replace a draft only with text found again in the original brief."""
    proposed = decision["evidence"]
    spans = _spans(brief, proposed, answers) if proposed else record["evidence"]
    suggested = record.pop("suggested", False)
    invalid = bool(proposed and len(spans) != len(set(proposed)))
    if invalid:
        spans = record["evidence"]
    reason = decision["reason"][:400]
    verdict = decision["verdict"]
    if verdict in ("conflict", "missing"):
        # A single sentence can contain both sides of a business conflict.
        # Losing a proposed fragment must never turn an objection into approval.
        if invalid or (suggested and not proposed):
            spans = [] if suggested else record["evidence"]
        record.update(status=verdict, reason=reason, evidence=spans)
        return
    # Similarity alone can never approve a binding. A reviewer must name its
    # supporting quotes when selecting among candidate passages.
    if suggested and (not proposed or invalid):
        spans = []
    quotes = [s["quote"] for s in spans]
    changed = evidence.anchors_changed(record["statement"], quotes)
    if spans and verdict == "supported" and not invalid and not changed:
        record.update(evidence=spans, reason=reason)
        return
    if not spans:
        record.update(status="unbound", evidence=[])
        return
    if changed:
        reason = "描述中的数据、控件或接口与原文不符。"
    elif invalid:
        reason = "复核返回的引用无法定位。"
    record.update(statement=basis(brief, spans), evidence=spans, status="fallback",
                  reason=reason + " 已按原文恢复。")


def finalize(brief, answers, records, questions, *, probe=False):
    """Recheck scope independently, preserving a one-to-one ordered map with legacy criteria."""
    by_rule = {}
    for record in records:
        if record["status"] == "unbound":
            continue
        spans = record["evidence"]
        rule = basis(brief, spans) if spans else record["statement"]
        if rule not in by_rule or record["status"] in ("conflict", "missing"):
            by_rule[rule] = record
    old = list(by_rule)
    rules = old if probe else coverage.checklist(brief, old, answers=answers)
    for rule, record in by_rule.items():
        if rule not in rules and record["status"] in ("conflict", "missing"):
            rules.append(rule)
    if not rules and not questions:
        questions.append("请补充要验证的具体操作、输入及可观察的预期结果。")
    cards = []
    for i, rule in enumerate(rules, 1):
        card = by_rule.get(rule)
        if not card:
            spans = _spans(brief, [rule], answers)
            if not spans:
                raise InvalidResult("补回的验收条件无法定位，请保留完整的需求原文。")
            card = _record(rule, spans, "fallback", "已从完整需求中补回遗漏的原文。")
        card["id"] = f"AC-{i:03d}"
        if card["status"] in ("conflict", "missing"):
            label = "需求冲突" if card["status"] == "conflict" else "业务信息缺失"
            question = f"{card['id']} {label} · {card['reason']}"
            if card["reason"] not in questions and question not in questions:
                questions.append(question)
        cards.append(card)
    return rules, cards


def valid(d):
    """Recompute bindings before publication and again for each report and sign-off."""
    if not d.get("p7"):
        return True
    if "exploration" in d:
        from . import delegate_explore
        from .storage import Conflict
        try:
            _, rows, cards = delegate_explore.design(d)
            return d["criteria"] == [row["source"] for row in rows] and d["acceptance"] == cards
        except (KeyError, TypeError, ValueError, Conflict):
            return False
    brief = "\n".join([d["requirement"], *d["answers"]])
    try:
        cards = d["acceptance"]
        if not cards or len(cards) != len(d["criteria"]):
            return False
        deferred = {r["card"]["id"] for r in d.get("deferred_criteria", [])}
        sequence = [f"AC-{i:03d}" for i in range(1, len(cards) + len(deferred) + 1)
                    if f"AC-{i:03d}" not in deferred]
        if len(sequence) != len(cards):
            return False
        for identity, card, rule in zip(sequence, cards, d["criteria"]):
            spans = card["evidence"]
            if (card["id"] != identity or card["status"] not in ("verified", "fallback")
                    or not card["statement"] or not spans or basis(brief, spans) != rule
                    or (card["statement"] != rule and (card["status"] == "fallback"
                        or evidence.anchors_changed(card["statement"], [s["quote"] for s in spans])))
                    or spans != _spans(brief, [s["quote"] for s in spans], d["answers"])
                    or any(not case_quality.quoted(s["quote"], brief) for s in spans)):
                return False
        from . import delegate_assertions
        return delegate_assertions.valid(d)
    except (KeyError, TypeError, IndexError, AttributeError, ValueError):
        return False


def sources(d):
    """The only synthetic sources allowed are exact, already checked multi-span groups."""
    return {rule: card["evidence"] for rule, card in zip(d.get("criteria", []), d.get("acceptance", []))
            if len(card["evidence"]) > 1 and card["status"] in ("verified", "fallback")}
