"""Physical browser and HTTP actions for an approved, frozen case."""
from __future__ import annotations

from . import cycle_runner, cycle_schedule
from .storage import Conflict


def partial_access(cycle, source, steps):
    """Apply the per-scenario grant at admission and again at the I/O boundary."""
    from . import delegate_dependencies
    d = cycle.get("delegation") or {}
    if not d.get("deferred_criteria"):
        return cycle["allow_writes"]
    if not steps:
        raise Conflict("独立场景缺少已核验的操作，未执行。")
    matches = [s for s in d.get("scenarios", []) if s["rule"] == source and s["status"] == "ready"]
    if steps[0]["method"] == "UI":
        access = delegate_dependencies.ui_access(steps)
    else:
        access = "write" if any(step["method"] != "GET" for step in steps) else "read"
    if len(matches) != 1 or access == "unknown" or matches[0].get("access", "read") != access:
        raise Conflict("操作与独立场景的授权范围不一致，未执行。")
    if access == "write" and not (cycle.get("authorized") and cycle["allow_writes"]):
        raise Conflict("当前周期未授权独立场景写入。")
    if access == "write":
        work = cycle.get("_work")
        if work is not None:
            if work.get("partial_writes", {}).get(source) != steps:
                raise Conflict("修正后的写入计划与分流时的操作或断言不一致，未执行。")
            count = sum(row["source"] == source for row in work["rows"])
        else:
            count = sum(case.get("basis") == source for case in cycle["cases"])
        if count != 1:
            raise Conflict("独立写入场景必须对应唯一用例，已阻止重复提交。")
    return access == "write"


def run_ui(service, cycle, case, progress, frame):
    from . import browser_environment, browser_scope, cycle_ui_runner
    if not cycle.get("authorized") or not cycle.get("browser_authorized"):
        raise Conflict("缺少浏览器操作授权。")
    browser_scope.authorized(cycle)  # Recheck model consent and legacy receipts at dispatch.
    if case.get("auto_ui"):
        case = {**case, "entry_path": cycle["entry_path"]}
    writes = partial_access(cycle, case.get("basis"), case.get("steps"))
    if cycle_schedule.instance(cycle, case) and (not writes or case.get("_instances") is None):
        raise Conflict("未核实本轮独立会话和写入授权，未操作页面。")
    if writes != cycle["allow_writes"]:
        cycle = {**cycle, "allow_writes": writes}
    navigator = None
    if cycle.get("ui_agent") and case.get("auto_ui"):
        from . import cycle_ui_agent, cycle_experience
        navigator = cycle_ui_agent.Navigator(
            service.ws, cycle["_controller"], case.get("_ui_experience") or cycle_experience.Experience(),
            case.get("_decision_event", lambda _: None), vision=cycle.get("ui_vision") is True,
            screenshot=cycle.get("ui_screenshot") is True, visual_id=cycle.get("ui_visual_id"))
        case = {**case, "_navigator": navigator}
    if cycle.get("login_required"):
        result = service.logins.execute_ui(cycle, case, progress, frame=frame, stopping=service.stop.is_set)
    else:
        path, _ = browser_environment.preference(service.ws)
        result = cycle_ui_runner.execute(cycle["origin"], case, progress, allow_writes=cycle["allow_writes"],
                                         frame=frame, stopping=service.stop.is_set, browser_path=path)
    if navigator:
        result["ui_decisions"] = navigator.trace
        if navigator.provisional:
            result["ui_provisional"] = True
        if navigator.title_steps:
            result["ui_title_steps"] = navigator.title_steps
        if result["status"] == "passed" and not cycle_ui_agent.covered(
                case, navigator.trace, provisional=navigator.provisional, title_steps=navigator.title_steps):
            result.update(status="unverified", summary="缺少与浏览器步骤对应的主控模型决策证据。")
    return result


def run_http(service, cycle, case, progress, frame):
    writes = partial_access(cycle, case.get("basis"), case["steps"])
    if not writes and any(step["method"] != "GET" for step in case["steps"]):
        raise Conflict("本轮未授权接口写入，未发送任何请求。")
    if cycle.get("login_required"):
        return service.logins.execute_http({**cycle, "allow_writes": writes}, case, progress)
    return cycle_runner.execute(cycle["origin"], case, progress)
