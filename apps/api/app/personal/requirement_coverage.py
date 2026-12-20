"""Read-time traceability, never an assertion that a test was executed."""
from __future__ import annotations

import json
import re
from collections import defaultdict

from .case_quality import quoted, review_issues


def clauses(text):
    # Keep decimal numbers and quoted values intact. A missing model point
    # must not remove the corresponding source sentence from the checklist.
    for part in re.split(r"[。；;！？?!\n]+|(?<!\d)\.(?:\s+|$)", text):
        fragment = re.sub(r"^\s*(?:(?:[-*#]+|\d+[.、)])\s*)?", "", part).strip()
        if fragment:
            yield fragment


def _matches(rule, source, rules):
    if not source:
        return False
    if quoted(rule, source):
        return True
    # A shared outcome alone cannot establish which actor or input it belongs to.
    snippet = source.rstrip("。；;！？?! .")
    return quoted(snippet, rule) and not any(
        other != rule and quoted(snippet, other) for other in rules)


def _draft_state(item, rule):
    if item.get("outdated") or item.get("conflict") or item["issues"]:
        return "review"
    if item["status"] == "rejected":
        return "missing"
    # Even when a point quotes several clauses, its result must match this clause.
    if not any(quoted(s["expected"].rstrip("。；;！？?! ."), rule) for s in item["content"]["steps"]):
        return "review"
    return "confirmed" if item["status"] == "confirmed" else "draft"


def design_trace(design):
    """Use actual point links; a scoped or excluded condition isn't an approved case."""
    if not design["criteria"] or design["mode"] == "imported":
        return []
    rows = []
    for index, rule in enumerate(design["criteria"], 1):
        points = [p for p in design["points"] if index in p["criteria"]]
        scope = [p for p in design["scope"] if index in p["criteria"]]
        selected = [p for p in scope if p["included"]]
        cases = [c["versions"][-1] for p in points for c in p["cases"]]
        if not points and scope and not selected:
            state = "excluded"
        elif len(points) < len(selected):
            state = "scope" if not design["scope_confirmed"] else "pending"
        elif not cases or any(not p["cases"] for p in points):
            state = "missing"
        elif any(review_issues(case) for case in cases):
            state = "review"
        elif not all(case["confirmed"] for case in cases):
            state = "draft"
        elif not any(quoted(s["expected"].rstrip("。."), rule) for c in cases for s in c["steps"]):
            state = "review"
        else:
            state = "confirmed"
        rows.append({"rule": rule, "state": state, "links": [c["title"] for c in cases]})
    texts = [design["requirement"], *(d.get("answer") or "" for d in design["dialogue"])]
    rules = dict.fromkeys(rule for text in texts for rule in clauses(text))
    for rule in rules:
        if not any(_matches(rule, c, rules) for c in design["criteria"]):
            rows.append({"rule": rule, "state": "missing", "links": []})
    return rows


def trace(db, task_id, groups):
    buckets = {}
    for row in db.execute("SELECT turn_id,inputs,progress FROM agent_work WHERE task_id=? ORDER BY rowid",
                          (task_id,)):
        inputs, progress = json.loads(row["inputs"]), json.loads(row["progress"])
        if progress.get("operation") not in ("design", "supplement", "answer"):
            continue
        key = inputs.get("origin_turn") or (inputs.get("design_id"), inputs["requirement"])
        bucket = buckets.setdefault(key, {"rules": {}, "artifacts": defaultdict(list)})
        texts = [inputs["requirement"], *(c.get("answer", "") for c in inputs.get("clarifications", [])),
                 inputs.get("answer", "")]
        for text in texts:
            for rule in clauses(text or ""):
                bucket["rules"][rule] = None
        for kind, item in groups.get(row["turn_id"], []):
            bucket["artifacts"][kind].append(item)

    rows = []
    for bucket in buckets.values():
        artifacts = bucket["artifacts"]
        for rule in bucket["rules"]:
            labels, states = [], []
            for scope in artifacts["scopes"]:
                for point in scope["points"]:
                    if not _matches(rule, point["source"], bucket["rules"]):
                        continue
                    matches = [d for d in artifacts["drafts"] if d["source"] == point["source"]
                               and d["point"] == point["title"]]
                    if not scope["confirmed"]:
                        states.append("scope")
                    elif not point["included"]:
                        states.append("excluded")
                    elif not matches:
                        states.append("pending")
                    labels.append(point["title"])
            for draft in artifacts["drafts"]:
                if _matches(rule, draft["source"], bucket["rules"]):
                    states.append(_draft_state(draft, rule))
                    labels.append(draft["content"]["title"])
            for item in artifacts["reuse"]:
                if _matches(rule, item.get("source"), bucket["rules"]):
                    states.append("review" if item.get("outdated") else "reuse")
                    labels.append(item["title"])
            if not states:
                pending = any(not q.get("answer") for q in artifacts["questions"])
                states.append("question" if pending and re.search("待定|待确认|未明确|不确定|未说明|尚未|如何|是否", rule)
                              else "missing")
            # Conservatively show the least resolved state when several points share a rule.
            order = ("missing", "question", "review", "scope", "excluded", "pending", "reuse", "draft", "confirmed")
            rows.append({"rule": rule, "state": min(states, key=order.index),
                         "links": list(dict.fromkeys(labels))})
    return rows
