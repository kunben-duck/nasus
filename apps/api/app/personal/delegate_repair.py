"""Bounded, durable revision of test drafts. No browser or transport retries here."""
from __future__ import annotations

from . import cycle_execution as execution, cycle_store as store, delegate_store as state, node_output
from .storage import Conflict, new_id

MAX_ROUNDS = 2
MAX_REPEAT_CALLS = 8
_STAGES = {"analysis": "需求评估", "semantic": "语义复核", "planning": "测试点设计",
           "generation": "用例生成", "review": "质量复核"}


class Revise(Exception):
    def __init__(self, target, reason, locations=()):
        self.target = target
        self.locations = locations
        super().__init__(reason)


def reserve(d, work):
    """Count repeated model work, not first attempts at downstream stages.

    Charge before releasing the DB lock. Pause/restart and returning to planning
    must never silently grant another allowance for the same preparation.
    """
    stage = d["stage"]
    manual = work.pop("explicit_retry", False)
    if stage not in _STAGES:
        return
    cursor = work.get("cursor", 0) if stage == "generation" else 0
    keys = [f"{stage}/{cursor}"]
    if stage == "semantic":
        # A selective recheck can shrink a batch or mix it with fresh IDs.
        # Count one repeated request if any member has already been reviewed.
        keys = ["semantic/" + a["id"] for a in d["acceptance"] if a["verification"] == "pending"][:8]
    seen = work.setdefault("requested", [])
    if work.get("repair") and any(key in seen for key in keys):
        if d.get("repair_calls", 0) >= MAX_REPEAT_CALLS:
            if not manual:
                raise Conflict(f"已达 {MAX_REPEAT_CALLS} 次额外模型请求上限，未自动重发。可授权重试当前节点。")
        else:
            d["repair_calls"] = d.get("repair_calls", 0) + 1
    seen.extend(key for key in keys if key not in seen)


def _finish_attempt(db, cycle, nodes, reason):
    """Close only this attempt's live activities. Keep completed peers unchanged."""
    run = cycle["runs"][-1]["id"]
    for node in nodes:
        row = db.execute("""SELECT kind FROM cycle_output WHERE task_id=? AND run_id=? AND activity_id=?
                            AND kind LIKE 'activity.%' AND kind!='activity.dependencies'
                            ORDER BY seq DESC LIMIT 1""", (cycle["id"], run, node[0])).fetchone()
        if row and row[0] == "activity.started":
            execution.event(db, cycle, *node, "activity.failed", reason)


def schedule(db, cycle, nodes, target, message, locations):
    """Only completed drafts and explicit reviewer findings arrive here."""
    d, work = cycle["delegation"], cycle["_work"]
    stage = d["stage"]
    work["in_flight"] = False
    if reason := store.stale(db, cycle):
        cycle["stale_reason"] = reason
        state.block(db, cycle, reason)
        return None
    repairs = d.setdefault("repairs", [])
    message = node_output.Recorder("", None).safe(" ".join(message.split()))[:500]
    _finish_attempt(db, cycle, nodes, message)
    exhausted = len(repairs) >= MAX_ROUNDS or d.get("repair_calls", 0) >= MAX_REPEAT_CALLS
    number = len(repairs) + 1
    note = dict(round=number, stage=stage, target=target, reason=message)
    prior = [node[0] for node in nodes] or work.get("requires", [])
    if not exhausted:
        repairs.append(note)
        correction = (new_id(), "reviewer", f"自主纠错 · 第 {number} 轮")
        execution._start(db, cycle, correction, prior, f"{_STAGES[stage]}未通过，返回{_STAGES[target]}。",
                         target=target)
        execution.event(db, cycle, *correction, "progress", message)
        prior = [correction[0]]
    # Even a user-authorized retry must return to the producer of the bad
    # draft and keep required evidence, not repeatedly check the same rows.
    if target in ("planning", "analysis") and not work.get("revise"):
        # Preserve the original user brief, referenced model and permissions.
        keep = {"requested", "required_evidence"}
        if target == "planning":
            keep.update(("quality", "context"))
        work = cycle["_work"] = {k: v for k, v in work.items() if k in keep}
        d.update(points=[], review="", reused=0, generated=0)
        if target == "analysis":
            retained = work.setdefault("required_evidence", [])
            retained.extend(locations)
            retained.extend([p["start"], p["end"]] for a in d.get("acceptance", [])
                            if a["verification"] != "pending" for p in a["evidence"])
            d.update(summary="", criteria=[], acceptance=[], risks=[], history_count=0, code_summary="")
    d.update(stage=target, questions=[], issue="", unknown=False)
    work.update(requires=prior, repair=note, in_flight=False)
    if exhausted:
        state.block(db, cycle, f"{_STAGES[stage]}已达到自主纠错上限，尚未启动测试。{message} 可授权重试{_STAGES[target]}。")
        return None
    text = f"第 {number}/{MAX_ROUNDS} 轮自主纠错 · {_STAGES[stage]} → {_STAGES[target]}，修正后重新核验。"
    execution.event(db, cycle, *correction, "activity.completed", text)
    store.record(cycle, text, run_id=cycle["runs"][-1]["id"])
    store.save(db, cycle, bump=False)
    return cycle
