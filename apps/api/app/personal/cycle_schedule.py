"""Select independent, host-bound business instances at the I/O boundary."""
from __future__ import annotations

from . import cycle_business, delegate_runtime
from .storage import Conflict


def enabled(cycle):
    return cycle.get("prepare_sessions") is True and any(c.get("environment") for c in cycle["cases"])


def _scope(cycle, run_id=None):
    return (cycle["project_id"], run_id or cycle["runs"][-1]["id"], cycle["origin"], cycle["entry_path"],
            cycle["build"], cycle.get("_login_id"))


def acquire(service, cycle):
    """Pop once. Only a pause or exact service-grant continuation can keep a marker."""
    from .cycle_environment import Instances
    prior = service._paused_instances.pop(cycle["id"], None)
    if not prior:
        return Instances()
    if prior[0] == _scope(cycle):
        return prior[1]
    run = cycle["runs"][-1]
    if run.get("network_source_run") and prior[0] == _scope(cycle, run["network_source_run"]):
        from . import browser_scope
        if browser_scope.matches_evidence(cycle, run):
            passed = {r["case_id"] for r in run["results"] if r["status"] == "passed"}
            labels = {env["instance"] for c in cycle["cases"]
                      if c["case_id"] in passed and (env := c.get("environment")) and env["mode"] != "continue"}
            return prior[1].retain(labels)
    return Instances()


def suspend(service, cycle, instances):
    """Keep only run-local identities, never browser objects or serialized state."""
    if instances is not None and not service.stop.is_set() and any(
            (c.get("environment") or {}).get("mode") == "continue" for c in cycle["cases"]):
        service._paused_instances[cycle["id"]] = _scope(cycle), instances


def instance(cycle, case):
    """A label alone can neither grant a write nor authorize parallel execution."""
    env = case.get("environment")
    if (case.get("auto_ui") and (not env or env.get("mode") != "fresh")
            and any(cycle_business.requires_fresh(s["action"]) for s in case.get("content", {}).get("steps", []))):
        raise Conflict("该场景要求新建独立会话，缺少对应的会话准备计划，未发送。")
    if not env and not (cycle.get("prepare_sessions") and case.get("auto_ui")):
        return None
    from . import delegate_environment
    if env != delegate_environment.expected(cycle, case):
        raise Conflict("业务实例与已复核的操作或依赖不一致，未启动该场景。")
    if not env:
        return None
    if not (case.get("auto_ui") and all(cycle.get(key) is True for key in (
            "authorized", "browser_authorized", "allow_writes", "prepare_sessions"))):
        raise Conflict("本轮缺少浏览器写入或独立会话准备授权。")
    identity = env["instance"]
    if env["mode"] == "continue":
        # Success is checked separately against this run's complete evidence.
        parents = delegate_runtime.prerequisites(cycle).get(case["case_id"], {})
        if not any(c["case_id"] in parents and (c.get("environment") or {}).get("instance") == identity
                   for c in cycle["cases"]):
            raise Conflict("没有绑定同一实例的前置场景，未在其他会话继续。")
    return identity


def _slot(cycle, case):
    """Only separate anonymous windows or side-effect-free GETs may share a wave."""
    try:
        key = instance(cycle, case)
    except Conflict:
        # Handle this item alone as unverified, preserving unaffected peers.
        return None
    if key:
        return ("session", key)
    if case["steps"] and all(step["method"] == "GET" for step in case["steps"]):
        return ("read", case["case_id"])
    return None


def batch(cycle, ready, width=3):
    """A signed-in task has one live tab. Unknown targets stay exclusive."""
    if cycle.get("login_required") or len(ready) < 2:
        return ready[:1]
    slots, group, group_type = set(), [], None
    for case in ready:
        if ("session", (case.get("environment") or {}).get("instance")) in slots:
            continue  # Only the first case for a given instance can possibly run in this wave.
        slot = _slot(cycle, case)
        if not slot:
            break
        if slots and slot[0] != group_type:
            break
        group_type = slot[0]
        if slot not in slots:
            slots.add(slot)
            group.append(case)
        if len(group) == width:
            break
    return group or ready[:1]
