"""Validation of model-driven UI grants, legacy P23 permissions and retained evidence.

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


def image_grant(cycle):
    """Omit absent permissions so diagram-only and pre-image receipts remain unchanged."""
    selected = {key: cycle[key] for key in ("ui_vision", "ui_screenshot") if cycle.get(key)}
    if selected and (cycle.get("ui_agent") is not True or len(selected) != 1
                     or any(value is not True for value in selected.values())):
        raise Conflict("图像发送权限与本周期的 UI 执行授权不一致，已停止执行。")
    if "ui_visual_id" in cycle:
        ref = cycle["ui_visual_id"]
        if not selected.get("ui_screenshot") or type(ref) is not str or len(ref) > 100 or ref.strip() != ref:
            raise Conflict("视觉模型与本周期的 UI 执行授权不一致，已停止执行。")
        selected["ui_visual_id"] = ref
    return selected


def agent_grant(cycle):
    """Standalone approved cases have no delegated requirement authorization."""
    keys = ("id", "project_id", "origin", "entry_path", "build_path", "build_field", "auto_ui",
            "authorized", "browser_authorized", "allow_writes", "login_required", "model_planning",
            "parallel_review", "auto_regress", "auto_bug", "ui_agent", "_controller")
    return {key: cycle.get(key) for key in keys} | image_grant(cycle)


def authorized(cycle):
    """Check the durable grant again at the browser boundary, never trust a case or model."""
    grant = cycle.get("_authorization", {})
    if not isinstance(grant, dict):
        raise Conflict("浏览器授权记录无效，已停止执行。")
    origins = cycle.get("browser_origins", [])
    agent = (cycle.get("ui_agent") or "_ui_authorization" in cycle or grant.get("ui_agent")
             or cycle.get("ui_vision") or cycle.get("ui_screenshot") or "ui_visual_id" in cycle)
    legacy = origins or cycle.get("_browser_authorization") or grant.get("browser_origins")
    if not agent and not legacy:
        return []

    permitted = cycle.get("authorized") and cycle.get("browser_authorized")
    if "delegation" in cycle:
        from . import delegate_store
        permitted = permitted and cycle_runner._same(grant, delegate_store.authorization(cycle))
    else:
        if agent:
            permitted = permitted and cycle_runner._same(cycle.get("_ui_authorization"), agent_grant(cycle))
        if legacy:
            expected = dict(origin=cycle["origin"], allow_writes=cycle["allow_writes"], browser_origins=origins)
            permitted = permitted and cycle_runner._same(cycle.get("_browser_authorization"), expected)
    if agent and (not permitted or cycle.get("ui_agent") is not True or not cycle.get("_controller")):
        raise Conflict("UI 执行模型或目标与本周期授权记录不一致，已停止执行。")
    if legacy and (not permitted or not isinstance(origins, list) or origins != normalize(origins, cycle["origin"])):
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
