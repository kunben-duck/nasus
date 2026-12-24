"""Repair only an unexecuted, grounded design, keeping the original grant and decision ledger."""
from __future__ import annotations

from copy import deepcopy

from . import (controller_loop, controller_plan, delegate_acceptance, delegate_assertions,
               delegate_dialogue)
from .storage import Conflict

# Admission failures, reviewer objections, dependencies and permission errors
# must never become executable by rebuilding a draft from a rejected plan.
_EVIDENCE = {"expected_evidence", "assertion_format", "assertion_mismatch"}


def regroup_dialogues(cycle):
    """Regroup only a complete first-turn contract under the current session grant."""

    d = cycle["delegation"]
    if "ui-automation" not in cycle.get("_skills", {}):
        return []
    rows = delegate_dialogue.contract(cycle)
    if not rows:
        return []
    # The complete original brief was just parsed without dropping any line.
    # Never reinterpret an unresolved decision or reuse a stale generated case.
    rules = [row["source"] for row in rows]
    if d["answers"]:
        brief = "\n".join([d["requirement"], *d["answers"]])
        cards, pending = delegate_acceptance.bound_turns(brief, d["answers"], rules), []
    else:
        cards, pending = delegate_acceptance.prepare(d["requirement"], rules, [], retry=False)
    candidate = dict(d, criteria=rules, acceptance=cards)
    candidate.pop("assertion_version", None)
    if pending or not delegate_acceptance.valid(candidate):
        return []
    d.update(dialogue_contract=True, criteria=rules, acceptance=cards)
    d.pop("assertion_version", None)
    delegate_assertions.bind(d)
    d.setdefault("repairs", []).append("已按独立会话授权重新核对原文，把同一次提问的操作和断言合并后交给独立复核。")
    return rows


def _candidates(cycle):
    d, w = cycle["delegation"], cycle["_work"]
    if (not d.get("p7") or not d.get("scenarios") or d.get("deferred_criteria")
            or d.get("html_probe") or d.get("exploration") or d.get("response_unknown")
            or d.get("pending_decisions") or d["questions"] or d.get("requires_new_cycle")
            or w.get("recovery_checked") or w.get("clarify") or w.get("rejected")
            or w.get("plans") or w.get("partial_writes") or w.get("field_retry")
            or not w.get("context") or not delegate_acceptance.valid(d)
            or "case-repair" not in cycle.get("_skills", {})):
        return []
    ids = {card["id"]: rule for card, rule in zip(d["acceptance"], d["criteria"], strict=True)}
    if len(d["scenarios"]) != len(ids) or {s["id"]: s["rule"] for s in d["scenarios"]} != ids:
        return []
    failures = {s["id"]: s["code"] for s in d["scenarios"] if s["status"] == "blocked"}
    if not failures:
        return []
    # Some old cycles split a single conversation into several write targets.
    # Only the complete, locally verified contract can merge those fragments.
    fragments = (set(failures.values()) == {"shared_target"} and not d["answers"]
                 and not d.get("strategies") and not d.get("review") and not w.get("rows"))
    if not fragments and (d["stage"] != "planning" or not set(failures.values()) <= _EVIDENCE):
        return []
    controller_plan.require(cycle, "case-repair")
    if fragments:
        return regroup_dialogues(cycle)
    if not delegate_assertions.bind(d):
        return []
    rows = delegate_assertions.drafts(cycle)
    if not rows:
        return []
    # Preserve already grounded rows including history links. Do not change
    # the scope or cardinality of a peer just to unstick another criterion.
    prior = {r["source"]: r for r in w.get("rows", [])}
    if len(prior) != len(w.get("rows", [])) or not prior.keys() <= set(d["criteria"]):
        return []
    for i, (card, draft) in enumerate(zip(d["acceptance"], rows, strict=True)):
        if card["id"] not in failures and draft["source"] in prior:
            rows[i] = prior[draft["source"]]
    if delegate_dialogue.contract(cycle):
        d["dialogue_contract"] = True
    return rows


def recover(cycle):
    """Try a different local strategy once. All changes are staged until the whole repair is valid."""
    if (cycle["cases"] or any(r["results"] or r.get("activities") for r in cycle["runs"])
            or cycle.get("_grant_reads") or not cycle.get("authorized")):
        return False
    candidate = dict(cycle, delegation=deepcopy(cycle["delegation"]), _work=deepcopy(cycle["_work"]))
    rows = _candidates(candidate)
    if not rows:
        return False
    d, w = candidate["delegation"], candidate["_work"]
    if not delegate_acceptance.valid(d) or d["criteria"] != [row["source"] for row in rows]:
        raise Conflict("修复后的操作与原文依据不一致，未执行。")
    prior = {s["id"]: s for s in d["strategies"]}
    d["strategies"] = []
    for card, row in zip(d["acceptance"], rows, strict=True):
        identity = card["id"]
        old = prior.get(identity, {})
        if old.get("status") == "designed":
            d["strategies"].append(old)
            continue
        steps = row["content"]["steps"]
        d["strategies"].append(dict(id=identity, status="designed", source="local",
                                    reason="已按原文证据恢复断言，交由独立复核。",
                                    action="；".join(s["action"] for s in steps),
                                    expected="；".join(s["expected"] for s in steps),
                                    history=old.get("history", []), attempts=old.get("attempts", 0) + 1))
    d.update(stage="planning", issue="", scenarios=[], review="", coverage=[])
    if not d.get("summary"):
        d["summary"] = f"沿用已确认的需求和澄清，从有效原文证据恢复 {len(rows)} 个场景。"
    d.pop("deferred_questions", None)
    note = f"已从原文证据恢复 {len(rows)} 个场景，保留授权与业务决策，进入依赖和覆盖复核。"
    d["repairs"].append(note)
    cycle["delegation"] = d
    cycle["_work"] = dict(requires=w.get("requires", []), context=w["context"], independent=rows,
                          retried=w.get("retried", []), recovery_checked=True,
                          quality=dict(summary=d["summary"], risks=d["risks"], questions=[], criteria=d["criteria"]))
    controller_plan.reset(cycle, note)
    controller_loop.record(cycle, "恢复已确认断言", note)
    return True
