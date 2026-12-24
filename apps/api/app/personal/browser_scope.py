"""Read-only validation of stored P23 authorizations and retained run evidence.

New UI operations do not grant or intercept browser services. An old sealed
result must still match its original grant and predecessor on re-evaluation.
"""
from __future__ import annotations

import httpx

from . import cycle_runner
from .storage import Conflict

MAX_ORIGINS = 16
_LEGACY_ERROR = "页面请求超出授权的测试环境，已阻止访问。"
PHASES = {"open": "打开页面", "prepare": "准备会话", "action": "业务操作"}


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
