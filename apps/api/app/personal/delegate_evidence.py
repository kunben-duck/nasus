"""Resolve evidence in the frozen user brief. Similarity can propose, never certify, a quote."""
from __future__ import annotations

import re

from . import case_quality, cycle_intent, delegate_coverage


_WIDTH = str.maketrans({n: n - 0xFEE0 for n in range(0xFF01, 0xFF5F)})
_NUMBER = re.compile(r"[+\-−]?\d+(?:,\d{3}(?!\d))*(?:\.\d+)?(?:[eE][+\-]?\d+)?[%‰]?")
_REQUEST = re.compile(r"\b(?:GET|POST|PUT|PATCH|DELETE)\s+/[^\s，。；,;!?！？]*"
                      r"(?:\?[^\s，。；,;！]*)?", re.I)
_BOOLEAN = re.compile(r"(?<![A-Za-z0-9_])(?:true|false|null)(?![A-Za-z0-9_])", re.I)
_LITERAL = re.compile(cycle_intent._QUOTE.pattern + r"|\x60[^\x60]*\x60|＂[^＂]*＂|＇[^＇]*＇")
_RESTRICTION = re.compile(r"(?:并非|严禁|不准|无须|不必|无需|请勿|\b(?:cannot|without|no|not allowed to))$", re.I)


def _sources(brief, answers):
    # Only attribute replies already present in the brief. Never add history or
    # an auxiliary model question as evidence.
    replies = list(answers)
    tail = "\n" + "\n".join(replies)
    if not replies or not brief.endswith(tail):
        yield 0, brief, "需求原文"
        return
    end = len(brief) - len(tail)
    yield 0, brief[:end], "需求原文"
    for n, reply in enumerate(replies, 1):
        yield end + 1, reply, f"第 {n} 次补充"
        end += len(reply) + 1


def _regions(brief, answers):
    """Keep offsets in the original, even when skipping background and examples."""
    for base, text, source in _sources(brief, answers):
        filtered = delegate_coverage.evidence_text(text)
        start = offset = 0
        for line, kept in zip(text.splitlines(True), filtered.splitlines(True)):
            offset += len(line)
            if line != kept:
                if start < offset - len(line):
                    yield base + start, text[start:offset - len(line)], source
                start = offset
        if start < offset:
            yield base + start, text[start:offset], source


def _word(c):
    return c.isascii() and (c.isalnum() or c == "_")


def _key(text):
    """Map presentation differences back to exact character positions. Never fold literal data."""
    chars, offsets = [], []
    literals = {m.start(): m.end() for m in _LITERAL.finditer(text)}
    wide = text.translate(_WIDTH)
    i = 0
    while i < len(text):
        if i in literals:
            end = literals[i]
            chars.extend('"' + text[i + 1:end - 1] + '"')
            offsets.extend(range(i, end))
            i = end
            continue
        char = wide[i]
        if char.isspace():
            # "12 3" must not turn into "123" and "not able" into "notable".
            if chars and _word(chars[-1]) and _word(wide[i + 1:i + 2]):
                chars.append(" ")
                offsets.append(i)
        else:
            if char == "。" and not (wide[i - 1:i].isdigit() and wide[i + 1:i + 2].isdigit()):
                char = "."
            chars.append(char)
            offsets.append(i)
        i += 1
    return "".join(chars), offsets


def _bounds(text):
    """Positions inside indivisible values are invalid quote boundaries."""
    protected = set()
    wide = text.translate(_WIDTH)
    for pattern, subject in ((_LITERAL, text), (_NUMBER, wide), (_REQUEST, text)):
        for match in pattern.finditer(subject):
            protected.update(range(match.start() + 1, match.end()))
    for i in range(1, len(wide)):
        if _word(wide[i - 1]) and _word(wide[i]):
            protected.add(i)
    return protected


def _record(text, start, source):
    return dict(quote=text, start=start, end=start + len(text), source=source)


def _negated(text, start):
    # Check the preceding word only, not the polarity of the entire brief.
    while start and text[start - 1].isspace():
        start -= 1
    left = max(0, start - 32)
    return case_quality._NEGATION.search(text, left, start) or _RESTRICTION.search(text, left, start)


def locate(brief: str, quote: str, *, answers=(), after=0) -> dict | None:
    """Return a contiguous span starting at or after the offset, with an exclusive end."""
    quote = quote.strip()
    target, _ = _key(quote)
    if not target.strip(".,;:!?"):
        return None
    regions = list(_regions(brief, answers))
    numbers = _NUMBER.findall(quote.translate(_WIDTH))
    # Prefer verbatim spelling if the same passage occurs in multiple formats.
    for literal in (True, False):
        for base, text, source in regions:
            if base + len(text) <= after:
                continue
            if literal:
                haystack, offsets, needle = text, range(len(text)), quote
            else:
                haystack, offsets = _key(text)
                needle = target if target in haystack else target.removesuffix(".")
            pos = haystack.find(needle)
            if pos < 0:
                continue
            protected = _bounds(text)
            while pos >= 0:
                start, end = offsets[pos], offsets[pos + len(needle) - 1] + 1
                if (base + start >= after and start not in protected and end not in protected
                        and not _negated(text, start)):
                    original = text[start:end]
                    if literal or _NUMBER.findall(original.translate(_WIDTH)) == numbers:
                        return _record(original, base + start, source)
                pos = haystack.find(needle, pos + 1)
    return None


def _terms(text):
    # Chinese bigrams allow short, non-contiguous action and result phrases to
    # be retrieved independently. No score or generated wording becomes evidence.
    terms = set()
    for token in re.findall(r"[a-z0-9_]+|[\u3400-\u9fff]+", text.translate(_WIDTH).casefold()):
        if token.isascii() or len(token) < 3:
            terms.add(token)
        else:
            terms.update(token[i:i + 2] for i in range(len(token) - 1))
    return terms


def candidates(brief: str, statement: str, *, answers=()) -> list[dict]:
    """Suggest up to four related original clauses for independent semantic review."""
    terms = _terms(statement)
    ranked = []
    for base, text, source in _regions(brief, answers):
        cursor = 0
        for clause in delegate_coverage._clauses(text):
            start = text.find(clause, cursor)
            if start < 0:
                continue
            cursor = start + len(clause)
            if (not clause or len(clause) > 2000 or delegate_coverage.scope_only(clause)
                    or delegate_coverage._CONTEXT.search(clause) or clause.endswith(("?", "？"))):
                continue
            tokens = _terms(clause)
            overlap = len(tokens & terms)
            if overlap:
                ranked.append((overlap / (len(tokens) + len(terms)), _record(clause, base + start, source)))
    ranked.sort(key=lambda pair: -pair[0])
    return [item for _, item in ranked[:4]]


def anchors_changed(statement: str, quotes: list[str]) -> bool:
    """Flag unsupported concrete facts. The reviewer handles scope, polarity and omissions."""
    def facts(text):
        values = {("literal", m[0][1:-1]) for m in _LITERAL.finditer(text)}
        plain = _LITERAL.sub(" ", text)
        values.update(("request", m[0].rstrip(".")) for m in _REQUEST.finditer(plain))
        values.update(("number", n) for n in _NUMBER.findall(plain.translate(_WIDTH)))
        values.update(("boolean", b.lower()) for b in _BOOLEAN.findall(plain))
        return values

    available = set()
    for quote in quotes:
        available.update(facts(quote))
    return not facts(statement).issubset(available)


def reviewed_reference(source, conditions, rules):
    """A planner may echo a reviewed label. Only a unique whole label can name a rule."""
    if not conditions:
        return None
    # Explicit IDs take precedence. Never interpret a number as a list position.
    for item in conditions:
        if source == item["id"]:
            return item
    if source in rules:
        return None
    key = _key(source)[0].removesuffix(".")
    if not key:
        return None
    matches = []
    for item in conditions:
        # Include the complete group, not its fragments. A model may have changed
        # line breaks or punctuation when copying a reviewed multi-source rule.
        for text in (item["statement"], rules[item["index"]]):
            if (_key(text)[0].removesuffix(".") == key
                    and not anchors_changed(source, [text]) and not anchors_changed(text, [source])):
                matches.append(item)
                break
    return matches[0] if len(matches) == 1 else None
