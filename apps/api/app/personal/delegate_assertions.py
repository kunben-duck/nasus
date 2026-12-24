"""Independent assertion bindings for reviewed acceptance records.

All indexes are one-based and local to a single card. Bindings describe
user intent only. They cannot supply actions, authorization or a verdict.
"""
from __future__ import annotations

import json

from . import (case_quality, cycle_business, cycle_intent, cycle_runner, delegate_acceptance,
               delegate_coverage, delegate_dependencies, delegate_dialogue, delegate_environment, delegate_evidence,
               delegate_http, dialogue_titles)
from .design import Case

VERSION = 1


def _refs(rule, spans, start, end):
    """Map a range in the composite basis to just its contributing original excerpts."""
    cursor, indices = 0, []
    for index, span in enumerate(spans, 1):
        text = span["quote"]
        pos = rule.index(text, cursor)
        cursor = pos + len(text)
        if pos < end and cursor > start:
            indices.append(index)
    if not indices:
        raise ValueError("断言未绑定原文片段。")
    return indices


def _http(rule, spans):
    request, rest = delegate_http._request(rule)
    parsed = cycle_runner.Step(**request, **delegate_http._assertion(rest))
    start = rule.rindex(rest)
    status = delegate_http._STATUS.match(rest)
    end = start + status.end()
    yield dict(type="expect_status", step=1, selector="", value=str(parsed.status),
               evidence=_refs(rule, spans, start + status.start(1), end))
    if parsed.field:
        yield dict(type="expect_json", step=1, selector=parsed.field,
                   value=json.dumps(parsed.expected, ensure_ascii=False, sort_keys=True),
                   evidence=_refs(rule, spans, rule.index(parsed.field, end), start + len(rest)))


def _ui(rule, spans):
    from . import delegate_strategy
    pairs = delegate_strategy.source_steps(rule)
    if not pairs:
        return
    ops = cycle_intent.plan(dict(steps=pairs), "/")
    cursor = 0
    for step, pair in enumerate(pairs, 1):
        expected = pair["expected"]
        source = delegate_evidence.locate(rule, expected, after=cursor)
        if not source or source["quote"] != expected:
            raise ValueError("无法定位该步骤的原文结果。")
        start, cursor = source["start"], source["end"]
        checks = [op for op in ops if op["source_step"] == step and op["action"].startswith("expect_")]
        original, amended = dialogue_titles.split(expected, cycle_business.dialogue_mode(ops, ""))
        parts = list(cycle_intent._parts(original))
        supplements = {}
        if amended:
            # The compiler already checked the original keyword and the
            # replacement for this mode. Keep the baseline, time and topic
            # attached to the checks that actually consume them.
            offset = start + len(original)
            for line in expected[len(original):].splitlines():
                if not line.strip():
                    continue
                index = rule.index(line, offset)
                offset = index + len(line)
                refs = _refs(rule, spans, index, offset)
                for action in dialogue_titles.applies_to(line):
                    supplements.setdefault(action, []).extend(refs)
        offset = 0
        for op, part in zip(checks, parts, strict=True):
            fragment = delegate_evidence.locate(original, part, after=offset)
            if not fragment:
                raise ValueError("断言与原文结果无法一一对应。")
            offset = fragment["end"]
            refs = _refs(rule, spans, start + fragment["start"], start + offset)
            refs.extend(supplements.get(op["action"], []))
            value = op["value"] or op["path"]
            if op["action"] == "expect_url" and value.startswith("/#/") and value not in part:
                value = value[1:]  # Only the authorized entry supplies the route for a hash-only assertion.
            yield dict(type=op["action"], step=step, selector=op["selector"], value=value, evidence=sorted(set(refs)))


def _derive(card, rule):
    """Unknown syntax stays with normal design. Never expose a partial list as complete."""
    if not rule or len(rule) > 2000:
        return []
    extract = _http if delegate_http._SIGNAL.search(rule) else _ui
    try:
        return [dict(id=f"{card['id']}-A{i:02d}", **assertion)
                for i, assertion in enumerate(extract(rule, card["evidence"]), 1)]
    except (ValueError, RecursionError):
        return []


def valid(d):
    """Recompute from the source instead of trusting saved fields or the model."""
    records = list(zip(d["acceptance"], d["criteria"], strict=True))
    if "assertion_version" not in d:
        return all("assertions" not in card for card, _ in records)
    if type(d["assertion_version"]) is not int or d["assertion_version"] != VERSION:
        return False
    return all(cycle_runner._same(card.get("assertions"), _derive(card, rule)) for card, rule in records)


def bind(d, *, resolved=False):
    """Upgrade a verified checkpoint or a fresh assessment, without re-evaluating it."""
    if not d.get("p7") or d.get("exploration") or d.get("html_probe"):
        return False
    if "assertion_version" in d:
        if not delegate_acceptance.valid(d):
            return False
        if not resolved:
            return True
    cards = d.get("acceptance", [])
    if not cards or len(cards) != len(d["criteria"]):
        return False
    # An incremental assessment can retain previously bound cards.
    for card, rule in zip(cards, d["criteria"]):
        if "assertions" in card and not cycle_runner._same(card["assertions"], _derive(card, rule)):
            return False
    bare = [{k: v for k, v in card.items() if k != "assertions"} for card in cards]
    if "assertion_version" not in d and not delegate_acceptance.valid(dict(d, acceptance=bare)):
        if not any(c["status"] in ("missing", "conflict") for c in cards):
            return False
    else:
        brief = "\n".join([d["requirement"], *d["answers"]])
        try:
            grouped = delegate_dialogue.grouped_evidence(d, brief)
        except ValueError:
            grouped = None
        if grouped:
            d["criteria"], d["acceptance"] = grouped
    for card, rule in zip(d["acceptance"], d["criteria"], strict=True):
        card["assertions"] = _derive(card, rule)
    d["assertion_version"] = VERSION
    return True


def _covered_answers(d, brief):
    """A new qualifier can restrict an operation even without a distinct observable outcome."""
    uncovered = list(brief)
    for card in d["acceptance"]:
        for span in card["evidence"]:
            uncovered[span["start"]:span["end"]] = " " * len(span["quote"])
    position = len(d["requirement"]) + 1
    for answer in d["answers"]:
        end = position + len(answer)
        if ("".join(uncovered[position:end]).strip(" ，,、。；;.\t\n\r")
                and not delegate_coverage.scope_only(answer, count=len(d["criteria"]))):
            return False
        position = end + 1
    return True


def drafts(cycle):
    """Propose exact-source drafts for the normal review and admission gates."""
    from . import delegate_strategy
    d = cycle["delegation"]
    if (d.get("assertion_version") != VERSION or not d.get("p7") or not delegate_acceptance.valid(d)
            or d.get("questions") or d.get("pending_decisions") or d.get("response_unknown")
            or d.get("deferred_criteria") or cycle.get("authorized") is not True or cycle.get("cases")
            or any(dec["status"] in {"pending", "excluded"} for dec in d.get("decisions", []))
            or any(r.get("results") or r.get("activities") or r.get("case_ids") for r in cycle.get("runs", []))):
        return []
    brief = "\n".join([d["requirement"], *d["answers"]])
    if (not _covered_answers(d, brief)
            or delegate_coverage.checklist(brief, d["criteria"], answers=d["answers"]) != d["criteria"]):
        return []
    rows, seen = [], set()
    writes = cycle.get("allow_writes") is True
    try:
        for card, rule in zip(d["acceptance"], d["criteria"], strict=True):
            if not card["assertions"]:
                return []
            title = "原文核验 · " + card["id"]
            content = delegate_strategy.local(rule, brief, title, allow_writes=writes)
            if not content:
                content = delegate_strategy.recover_literal(rule, brief, card["id"], "expected_evidence",
                                                            allow_writes=writes)
            if not content:
                return []
            if not delegate_http._SIGNAL.search(rule):
                if cycle.get("browser_authorized") is not True:
                    return []
                steps = cycle_intent.plan(content, cycle["entry_path"])
                if not writes and delegate_dependencies.ui_access(steps) != "read":
                    return []
                signature = delegate_environment.submission(rule, steps)
                if signature:
                    if not delegate_environment.enabled(cycle) or signature in seen:
                        return []
                    seen.add(signature)
            rows.append(dict(point=title, source=rule, content=content))
        case_quality.check_batch([Case.model_validate(r["content"]) for r in rows])
        return rows if all(delegate_coverage.links(d["criteria"], rows)) else []
    except (ValueError, RecursionError):
        return []


def matches(d, source, steps):
    """Check an exact AC's typed outcomes again at admission and reporting.

    Composite and legacy case sources retain the normal coverage checks.
    A mapped AC must retain every assertion, in order, on its original step.
    """
    if "assertion_version" not in d or source not in d.get("criteria", []):
        return True
    if d["assertion_version"] != VERSION or not steps:
        return False
    card = d["acceptance"][d["criteria"].index(source)]
    assertions = card.get("assertions")
    if not cycle_runner._same(assertions, _derive(card, source)):
        return False
    if not assertions:
        return True
    actual = []
    for index, item in enumerate(steps, 1):
        if item["method"] == "UI":
            if item["action"].startswith("expect_"):
                actual.append((item["action"], item["source_step"], item["selector"], item["value"] or item["path"]))
        else:
            actual.append(("expect_status", index, "", str(item["status"])))
            if item.get("field"):
                actual.append(("expect_json", index, item["field"],
                               json.dumps(item["expected"], ensure_ascii=False, sort_keys=True)))
    expected = []
    for assertion in assertions:
        value = assertion["value"]
        if assertion["type"] == "expect_url" and value.startswith("#/"):
            value = steps[0]["path"].split("#")[0].split("?")[0] + value
        expected.append((assertion["type"], assertion["step"], assertion["selector"], value))
    return expected == actual
