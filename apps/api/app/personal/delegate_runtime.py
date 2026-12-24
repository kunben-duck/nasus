"""Bind business dependencies to frozen case IDs and current-run evidence only."""
from __future__ import annotations

from . import cycle_quality


def _bindings(d):
    checks = {r["criterion"]: list(dict.fromkeys(c["case_id"] for c in r["checks"]))
              for r in d.get("coverage", [])}
    return {s["id"]: checks.get(s["rule"], []) for s in d.get("scenarios", []) if s["status"] == "ready"}


def prerequisites(cycle):
    """One condition may use several cases. All predecessor cases must pass in this run."""
    d = cycle.get("delegation") or {}
    if not any(s["depends_on"] and s["status"] == "ready" for s in d.get("scenarios", [])):
        return {}
    bindings = _bindings(d)
    result = {}
    for s in d["scenarios"]:
        for parent in s["depends_on"]:
            for cid in bindings.get(s["id"], []):
                # A missing or circular binding cannot act as its own pass.
                for other in bindings.get(parent) or [None]:
                    result.setdefault(cid, {})[other] = parent
    return result


def order(cases, parents):
    """Stable ordering for independent reads. An unresolved graph never grants a pass."""
    if not parents:
        return cases
    remaining, ordered, done = list(cases), [], set()
    while remaining:
        ready = [case for case in remaining if done.issuperset(parents.get(case["case_id"], {}))]
        if not ready:
            # The live readiness check will mark cyclic/unbound cases unverified.
            return ordered + remaining
        ordered.extend(ready)
        done.update(c["case_id"] for c in ready)
        remaining = [case for case in remaining if case["case_id"] not in done]
    return ordered


def blocked(cycle, cid):
    required = prerequisites(cycle).get(cid)
    if not required:
        return ""
    run = cycle["runs"][-1]
    cases = {c["case_id"]: c for c in cycle["cases"]}
    results = {}
    for result in run["results"]:
        key = result["case_id"]
        results[key] = None if key in results else result
    for other, identity in required.items():
        if other not in cases or other not in run["case_ids"] or not results.get(other):
            return f"前置场景 {identity} 缺少本轮有效证据，未执行后续操作。"
        status, reason = cycle_quality._result(cases[other], results[other])
        if status != "passed":
            label = "断言失败" if status == "failed" else "未验证"
            return f"前置场景 {identity} {label}，未执行后续操作。{reason[:160]}"
    return ""


def refresh(cycle):
    """Project the current run onto the scenario panel. Never use panel state for admission."""
    d = cycle.get("delegation") or {}
    if not d.get("scenarios"):
        return
    run = cycle["runs"][-1]
    bindings = _bindings(d)
    tasks = {t["case_id"]: t for t in run.get("plan", {}).get("tasks", []) if t.get("case_id")}
    statuses = {"done": "passed", "failed": "failed", "unverified": "blocked", "running": "running"}
    results = {item["case_id"]: item for item in run["results"]}
    for scene in d["scenarios"]:
        scene.pop("execution_status", None)
        scene.pop("activity_id", None)
        scene.pop("execution_reason", None)
        ids = bindings.get(scene["id"], [])
        if not ids:
            continue
        states = [statuses.get(tasks.get(cid, {}).get("status")) for cid in ids]
        state = next((v for v in ("failed", "blocked", "running") if v in states), None)
        if state is None and all(v == "passed" for v in states):
            state = "passed"
        if state:
            scene["execution_status"] = state
            cid = ids[states.index(state)]
            if ref := run.get("activities", {}).get(cid):
                scene["activity_id"] = ref
            if cid in results:
                scene["execution_reason"] = results[cid]["summary"][:320]
