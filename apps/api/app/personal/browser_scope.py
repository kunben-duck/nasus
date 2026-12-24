"""Explicit browser service grants and recovery of interrupted cases on the same build."""
from __future__ import annotations

from copy import deepcopy

import httpx

from . import cycle_runner
from .storage import Conflict

MAX_ORIGINS = 16
_LEGACY_ERROR = "页面请求超出授权的测试环境，已阻止访问。"
PHASES = {"open": "打开页面", "prepare": "准备会话", "action": "业务操作"}


def candidate(url: httpx.URL) -> str:
    """Return a displayable origin only. Never resolve a denied host or retain its path."""
    try:
        if url.userinfo or url.scheme not in {"http", "https"} or not url.raw_host:
            return ""
        base = str(url.copy_with(path="/", query=None, fragment=None))
        return cycle_runner.validate_origin(base)
    except (ValueError, UnicodeError, httpx.InvalidURL):
        return ""


def normalize(values, primary):
    try:
        # HTTPX may retain an explicit default port for mixed-case schemes.
        origins = [cycle_runner.validate_origin(v.strip().lower()) for v in values]
    except (ValueError, AttributeError, httpx.InvalidURL):
        raise Conflict("额外服务须为完整的 HTTP(S) 来源，仅包含协议、主机和可选端口，不能含路径、凭据或通配符。") from None
    if (cycle_runner.validate_origin(primary.lower()) in origins
            or len(origins) != len(set(origins)) or len(origins) > MAX_ORIGINS):
        raise Conflict("额外服务不能重复或包含主站，最多授权 16 个。")
    return sorted(origins)


def bind(cycle, origins):
    """Only the two explicit authorization commands can set this scope."""
    cycle["browser_origins"] = origins
    if "delegation" in cycle:
        from . import delegate_store
        cycle["_authorization"] = delegate_store.authorization(cycle)
    else:
        cycle["_browser_authorization"] = dict(origin=cycle["origin"], allow_writes=cycle["allow_writes"],
                                               browser_origins=list(origins))


def authorized(cycle):
    """Check the durable grant again at the browser boundary, never trust a case or model."""
    origins = cycle.get("browser_origins", [])
    if not origins and not cycle.get("_browser_authorization") and not cycle.get("_authorization", {}).get("browser_origins"):
        return []
    if "delegation" in cycle:
        from . import delegate_store
        matches = cycle_runner._same(cycle.get("_authorization"), delegate_store.authorization(cycle))
    else:
        expected = dict(origin=cycle["origin"], allow_writes=cycle["allow_writes"], browser_origins=origins)
        matches = cycle_runner._same(cycle.get("_browser_authorization"), expected)
    if (not matches or not cycle.get("authorized") or not cycle.get("browser_authorized")
            or not isinstance(origins, list) or origins != normalize(origins, cycle["origin"])):
        raise Conflict("浏览器服务范围与本周期授权不一致，已停止执行。")
    return origins


def _blocked(row):
    """None means a different failure. An empty set denotes a pre-P23 diagnostic."""
    if row["status"] != "unverified" or not row["steps"]:
        return None
    denied = [n for n in row.get("network", []) if n["severity"] == "blocked"]
    if denied:
        if all(item["grantable"] and item["origin"] for item in denied):
            return {item["origin"] for item in denied}
        return None
    step = row["steps"][-1]
    if "network" not in row and step.get("method") == "UI" and step.get("actual") == _LEGACY_ERROR:
        return set()
    return None


def options(cycle):
    if (cycle["status"] != "blocked" or cycle.get("_active") or not cycle.get("browser_authorized")
            or not cycle.get("authorized") or cycle.get("signature") or cycle.get("stale_reason")
            or cycle.get("_pending_write_grant") or not cycle["runs"]
            or len(cycle.get("browser_origins", [])) >= MAX_ORIGINS):
        return {}
    run = cycle["runs"][-1]
    if not cycle["cases"]:
        from . import delegate_explore
        hits = [n for n in run.get("exploration_network", []) if n["severity"] == "blocked"]
        if (hits and all(n["grantable"] for n in hits) and not run["results"] and not run["report"]
                and cycle.get("delegation", {}).get("stage") == "analysis" and delegate_explore.supported(cycle)):
            return dict(can_authorize_origins=True, pending_origins=sorted({n["origin"] for n in hits}),
                        origin_confirm_repeat=False)
        return {}
    ids = {c["case_id"] for c in cycle["cases"]}
    if (not run.get("report") or not run.get("finished_at") or run.get("error")
            or run["build"] != cycle["build"] or len(run["results"]) != len(ids)
            or {r["case_id"] for r in run["results"]} != ids or set(run["case_ids"]) != ids):
        return {}
    blocked = [r for r in run["results"] if _blocked(r) is not None]
    if not blocked:
        return {}
    pending = sorted(set().union(*(_blocked(r) for r in blocked)) - set(cycle.get("browser_origins", [])))
    repeat = cycle["allow_writes"] and any(r.get("network_replay_safe") is not True for r in blocked)
    return dict(can_authorize_origins=True, pending_origins=pending, origin_confirm_repeat=repeat)


def _retry_cases(cycle, source, additions):
    from . import delegate_runtime
    covered = set(source.get("browser_origins", [])) | additions
    retry = {row["case_id"] for row in source["results"]
             if (required := _blocked(row)) is not None and required <= covered
             and (not required or required & additions)}
    parents = delegate_runtime.prerequisites(cycle)
    # Include only dependents which never started because a prerequisite was blocked.
    skipped = {r["case_id"] for r in source["results"] if not r["steps"] and r["status"] == "unverified"
               and r["summary"].startswith("前置场景 ")}
    while children := {cid for cid in skipped - retry if retry.intersection(parents.get(cid, {}))}:
        retry.update(children)
    return retry


def grant(db, cycle, command):
    from . import controller_plan, cycle_batches, cycle_store as store
    info = options(cycle)
    if (not info or not command.browser_origins
            or command.model_dump(exclude_defaults=True).keys() - {"revision", "action", "browser_origins", "confirm_repeat"}):
        raise Conflict("仅可为当前运行中受阻的服务单独补充授权。")
    additions = normalize(command.browser_origins, cycle["origin"])
    if info["pending_origins"] and not set(additions).issubset(info["pending_origins"]):
        raise Conflict("只能选择本轮已发现且尚未授权的受阻服务。")
    all_origins = normalize([*authorized(cycle), *additions], cycle["origin"])
    source = cycle["runs"][-1]
    if source.get("prerequisite_reports") and (reason := cycle_batches.dependency_issue(db, cycle)):
        raise Conflict(reason)
    if source.get("exploration_network") and not cycle["cases"]:
        from . import delegate_store
        if additions != info["pending_origins"]:
            raise Conflict("请核对本次只读探索所需的全部服务。")
        bind(cycle, all_origins)
        source["browser_origins"] = list(all_origins)
        delegate_store.continue_design(cycle, store.Action(revision=cycle["revision"], action="retry"))
        store.record(cycle, "已补充只读探索服务授权 · " + "、".join(additions), run_id=source["id"])
        return
    retry = _retry_cases(cycle, source, set(additions))
    if not retry:
        raise Conflict("选择的来源未覆盖任一受阻用例需要的全部服务。")
    if info["origin_confirm_repeat"] and not command.confirm_repeat:
        raise Conflict("受阻用例可能已经写入，请先核实结果并确认允许重新执行。")
    bind(cycle, all_origins)
    text = "补充浏览器服务授权 · " + "、".join(additions) + f" · 从受阻用例继续，共 {len(retry)} 条"
    store.queue(cycle, "retry", cycle["build"], text)
    run = cycle["runs"][-1]
    kept = [r for r in source["results"] if r["case_id"] not in retry]
    run.update(network_source_run=source["id"], retained_case_ids=[r["case_id"] for r in kept],
               results=deepcopy(kept))
    if source.get("prerequisite_reports"):
        run["prerequisite_reports"] = source["prerequisite_reports"].copy()
    if "_skills" in cycle:
        statuses = {r["case_id"]: r["status"] for r in kept}
        for task in run["plan"]["tasks"]:
            if task.get("case_id") in statuses:
                status = statuses[task["case_id"]]
                task.update(status="done" if status == "passed" else status, reason="沿用同构建原始证据，未重复执行")
        controller_plan.change(cycle, text)


def matches_evidence(cycle, run):
    """A grant may resume only the preceding sealed attempt on this build."""
    if len(cycle["runs"]) < 2 or run["kind"] != "retry":
        return False
    source = cycle["runs"][-2]
    if (run["network_source_run"] != source["id"] or not source.get("report") or not source["finished_at"]
            or source["error"] or source["build"] != run["build"] or source["case_ids"] != run["case_ids"]):
        return False
    additions = set(run.get("browser_origins", [])) - set(source.get("browser_origins", []))
    retry = _retry_cases(cycle, source, additions)
    expected = [r for r in source["results"] if r["case_id"] not in retry]
    ids = [r["case_id"] for r in expected]
    return (bool(additions and retry) and run.get("retained_case_ids") == ids
            and cycle_runner._same(expected, [r for r in run["results"] if r["case_id"] in ids]))
