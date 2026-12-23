"""Physical browser and HTTP actions for an approved, frozen case."""
from __future__ import annotations

from . import cycle_runner
from .storage import Conflict


def run_ui(service, cycle, case, progress, frame):
    from . import browser_environment, cycle_ui_runner
    if not cycle.get("browser_authorized"):
        raise Conflict("缺少浏览器操作授权。")
    if case.get("auto_ui"):
        case = {**case, "entry_path": cycle["entry_path"]}
    if cycle.get("login_required"):
        return service.logins.execute_ui(cycle, case, progress, frame=frame, stopping=service.stop.is_set)
    path, _ = browser_environment.preference(service.ws)
    return cycle_ui_runner.execute(cycle["origin"], case, progress, allow_writes=cycle["allow_writes"],
                                   frame=frame, stopping=service.stop.is_set, browser_path=path)


def run_http(service, cycle, case, progress, frame):
    if not cycle["allow_writes"] and any(step["method"] != "GET" for step in case["steps"]):
        raise Conflict("本轮未授权接口写入，未发送任何请求。")
    if cycle.get("login_required"):
        return service.logins.execute_http(cycle, case, progress)
    return cycle_runner.execute(cycle["origin"], case, progress)
