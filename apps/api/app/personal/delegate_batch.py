"""Batch-local reuse of confirmed designs. Each child compiles and executes its own plan."""
from __future__ import annotations

import json
from collections import Counter

from . import cycle_runner, cycle_store, delegate_http


def outside_batch(db, cycle, history):
    """Sibling designs use the exact-match path below, never approximate project search."""
    if not history or not cycle.get("batch_id"):
        return history
    owners = {r[0] for r in db.execute("""
        SELECT id FROM test_cycles WHERE project_id=? AND json_extract(data,'$.batch_id')=?
    """, (cycle["project_id"], cycle["batch_id"]))}
    return [item for item in history if item["design_id"] not in owners]


def _compatible(cycle, other):
    keys = ("project_id", "batch_id", "origin", "entry_path", "environment", "build_source", "build",
            "build_path", "build_field", "authorized", "browser_authorized", "allow_writes",
            "login_required", "_login_id")
    if any(other.get(key) != cycle.get(key) for key in keys):
        return False
    d, prior = cycle["delegation"], other["delegation"]
    return (d["design_id"] != prior["design_id"] and not other.get("stale_reason")
            and prior["stage"] == "execution" and prior["review"]
            and d["include_code"] == prior["include_code"]
            and d.get("html_probe") == prior.get("html_probe")
            and ("exploration" in d) == ("exploration" in prior))


def _candidates(db, cycle, sources):
    """Use the original owner when several siblings reference the same immutable revision."""
    from . import delegate_store

    matches = {}
    if (not cycle.get("batch_id") or not sources or "history-search" not in cycle.get("_skills", {})
            or cycle["allow_writes"] or cycle.get("_bind_build")):
        return matches
    rows = db.execute("""
        SELECT data FROM test_cycles WHERE project_id=? AND json_extract(data,'$.batch_id')=?
          AND id<>? AND status<>'stale' AND json_extract(data,'$.delegation.stage')='execution'
        ORDER BY rowid
    """, (cycle["project_id"], cycle["batch_id"], cycle["id"]))
    for row in rows:
        other = json.loads(row[0])
        if not _compatible(cycle, other):
            continue
        wanted = [c for c in other["cases"] if c["basis"] in sources and not c.get("batch_source_cycle_id")
                  and c["steps"] and all(s["method"] in ("GET", "UI") for s in c["steps"])]
        # A signed cycle keeps its report after the original brief changes. Check
        # the brief and current approvals afresh before sharing any design.
        if not wanted or delegate_store.stale(db, other):
            continue
        ids = [c["case_id"] for c in wanted]
        available = {c["case_id"]: c for c in cycle_store.candidates(db, cycle["project_id"], ids)}
        for case in wanted:
            current = available.get(case["case_id"])
            if current and all(cycle_runner._same(current[k], case[k]) for k in current):
                matches.setdefault(case["basis"], {}).setdefault(case["case_id"], (other["id"], case))
    return matches


def draft_reads(db, cycle, brief):
    """Skip generation only for unambiguous GETs grounded in this requirement."""
    work = cycle["_work"]
    points = work["points"]
    counts = Counter(p["source"] for p in points)
    candidates = _candidates(db, cycle, {source for source, n in counts.items() if n == 1})
    if not candidates:
        return 0
    pending = []
    for point in points:
        source = point["source"]
        matches = candidates.get(source, {})
        if len(matches) == 1 and delegate_http.explicit_read(source, brief, point["title"]):
            _, prior = next(iter(matches.values()))
            if not prior["auto_ui"] and not prior["content"]["precondition"]:
                # A draft can still be rejected, repaired, or independently admitted if
                # the sibling changes before the final transaction. Do not pin the ID yet.
                work["rows"].append(dict(point=point["title"], source=source, content=prior["content"]))
                continue
        pending.append(point)
    work["points"] = pending
    return len(points) - len(pending)


def bind(db, cycle):
    """Deduplicate after full local review, in the same transaction as publication."""
    work = cycle["_work"]
    rows = work["rows"]
    candidates = _candidates(db, cycle, {row["source"] for row in rows})
    origins = {}
    for row, plan in zip(rows, work["plans"], strict=True):
        if row.get("based_on"):
            continue
        for cid, (owner, prior) in candidates.get(row["source"], {}).items():
            if (row.get("case_id", cid) != cid or cid in origins or prior["content"] != row["content"]
                    or prior["auto_ui"] != plan["auto_ui"] or not cycle_runner._same(prior["steps"], plan["steps"])):
                continue
            row.update(case_id=cid, revision=prior["revision"], design_revision=prior["design_revision"])
            origins[cid] = owner
            break
    reused = sum(bool(row.get("case_id")) for row in rows)
    cycle["delegation"].update(batch_reused=len(origins), reused=reused, generated=len(rows) - reused)
    return origins
