"""Explicit, version-bound write consent, consumed only at durable cycle checkpoints."""
from __future__ import annotations

from copy import deepcopy

from . import (controller_plan, cycle_execution, cycle_quality, cycle_store as store, delegate_acceptance,
               delegate_dependencies, delegate_runtime, delegate_scope, delegate_store)
from .storage import Conflict, new_id


def _scope(cycle):
    d = cycle["delegation"]
    return dict(run_id=cycle["runs"][-1]["id"], origin=cycle["origin"], entry_path=cycle["entry_path"],
                design_id=d["design_id"], design_revision=d["design_revision"], build=cycle["build"])


def _read_only(case):
    steps = case["steps"]
    if not steps or case.get("environment"):
        return False
    if case.get("auto_ui"):
        return delegate_dependencies.ui_access(steps) == "read"
    return all(step["method"] == "GET" for step in steps)


def _partial(cycle):
    # Only verified, independently executed reads may be carried into a supplemental run.
    d, run = cycle["delegation"], cycle["runs"][-1]
    if (not d.get("deferred_criteria") or not cycle["cases"]
            or any(not _read_only(case) for case in cycle["cases"])):
        return False
    if cycle["status"] == "running":
        return True
    if cycle["status"] != "blocked" or not run.get("report") or run["error"] or cycle["issues"]:
        return False
    results, blockers = cycle_quality._evaluate(cycle, run)
    return not blockers and all(status == "passed" for _, _, status, _ in results)


def available(cycle):
    d = cycle.get("delegation")
    work = cycle.get("_work", {})
    strategy = work.get("strategy", {})
    if (not d or not cycle.get("_skills") or not cycle["authorized"] or not cycle["browser_authorized"]
            or cycle.get("signature") or cycle.get("stale_reason") or cycle.get("_pending_write_grant")
            or cycle.get("prepare_sessions") or cycle.get("_grant_reads") or d.get("requires_new_cycle")
            or d.get("response_unknown") or work.get("field_retry") or work.get("repair")
            or strategy.get("objections") or strategy.get("pending_objection")
            or d.get("pending_decisions") or d["questions"] or d.get("html_probe") or d.get("exploration")
            or any(c["status"] in {"conflict", "missing"} for c in d.get("acceptance", []))
            or any(i["card"]["status"] not in {"verified", "fallback"} for i in d.get("deferred_criteria", []))):
        return False
    # An active batch may have another worker executing alongside this child.
    # A stopped child can re-enter the normal exclusive queue after authorization.
    if cycle.get("batch_id") and cycle["status"] != "blocked":
        return False
    if not delegate_store.preparing(cycle):
        return _partial(cycle)
    if cycle["cases"] or any(r["results"] or r.get("activities") for r in cycle["runs"]):
        return False
    if cycle["status"] == "blocked":
        return bool(work.get("design_stop") and d.get("scenarios") and work.get("context"))
    return cycle["status"] in {"queued", "running"} and not work.get("clarify")


def _event(db, cycle, text):
    node = (new_id(), "controller", "补充写入授权")
    cycle_execution._start(db, cycle, node, cycle.get("_work", {}).get("requires", []), "核对原任务与用户授权")
    cycle_execution.event(db, cycle, *node, "activity.completed", text)
    store.record(cycle, text, run_id=cycle["runs"][-1]["id"])
    return node[0]


def request(db, cycle, command):
    scope = command.write_scope
    if (not available(cycle) or not scope or not scope.confirm
            or scope.model_dump(exclude={"confirm", "prepare_sessions"}) != _scope(cycle)
            or (cycle["allow_writes"] and not scope.prepare_sessions)
            or command.model_dump(exclude_defaults=True).keys() - {"revision", "action", "write_scope"}):
        raise Conflict("请核对当前需求版本、运行、构建和目标，单独确认本周期写入授权。")
    cycle["_pending_write_grant"] = scope.model_dump()
    if cycle.get("_active"):
        _event(db, cycle, "已收到写入授权，当前操作仍按原权限完成，待安全检查点核对。")
    else:
        checkpoint(db, cycle, manual=True)


def _resume_partial(cycle):
    """Rebuild only deferred strategies. Keep the old report and its exact evidence."""
    d = cycle["delegation"]
    cases = cycle["cases"]
    remaining = [dict(id=item["card"]["id"], rule=item["rule"], statement=item["card"]["statement"])
                 for item in d["deferred_criteria"]]
    rows = [dict(case_id=c["case_id"], revision=c["revision"], design_revision=c["design_revision"],
                 point=c["point"], source=c["basis"], content=c["content"]) for c in cases]
    cycle["_grant_reads"] = cases
    cycle["_granted_read_runs"] = [r["id"] for r in cycle["runs"]]
    cycle["cases"] = []
    _restore_rules(d)
    d.update(points=[row["point"] for row in rows], reused=len(rows), generated=0, review="", coverage=[])
    # Pin approved read cases without adding them to the model's historical suggestions.
    context = dict(history=list(rows), code_summary=d["code_summary"], _roots=cycle.pop("_grant_roots", []))
    cycle["_work"] = dict(rows=rows, points=[], cursor=0, context=context,
                          strategy=dict(remaining=remaining, unresolved=[], objections=[], revisited=[]))
    delegate_dependencies.analyze(cycle)
    store.queue(cycle, "supplement", cycle["build"], "补充写入授权，仅重新推导原受限场景")
    cycle["runs"][-1]["read_source_run"] = cycle["runs"][-2]["id"]


def _restore_rules(d):
    entries = delegate_dependencies._entries(d)
    d.update(stage="planning", criteria=[i["rule"] for i in entries], acceptance=[i["card"] for i in entries],
             issue="", scenarios=[], strategies=[], planning_batches=[], points=[], reused=0, generated=0,
             review="", coverage=[])
    for key in ("deferred_questions", "deferred_criteria"):
        d.pop(key, None)
    if not delegate_acceptance.valid(d):
        raise Conflict("原验收条件或原文证据未通过核对，不能补充写入授权。")


def _regroup_dialogues(cycle):
    """Rebuild from the original brief after a pre-execution stop and a new session grant."""
    from . import delegate_dialogue

    d = cycle["delegation"]
    if "ui-automation" not in cycle.get("_skills", {}):
        return
    rows = delegate_dialogue.contract(cycle)
    if not rows:
        return
    # The complete original brief was just parsed without dropping any line.
    # Never reinterpret an unresolved decision or reuse a stale generated case.
    rules = [row["source"] for row in rows]
    if d["answers"]:
        cards, pending = delegate_acceptance.bound_turns(delegate_store.requirement(cycle), d["answers"], rules), []
    else:
        cards, pending = delegate_acceptance.prepare(d["requirement"], rules, [], retry=False)
    if pending or not delegate_acceptance.valid(dict(d, criteria=rules, acceptance=cards)):
        return
    d.update(dialogue_contract=True, criteria=rules, acceptance=cards)
    cycle["_work"].update(independent=rows)
    cycle["_work"]["quality"]["criteria"] = rules
    d.setdefault("repairs", []).append("已按独立会话授权重新核对原文，把同一次提问的操作和断言合并后交给独立复核。")


def _apply(db, cycle, prepare):
    d = cycle["delegation"]
    cycle.update(allow_writes=True, prepare_sessions=prepare)
    if not delegate_store.preparing(cycle):
        _resume_partial(cycle)
        delegate_scope.validate(db, cycle["project_id"], cycle["_work"]["context"])
    else:
        work = cycle["_work"]
        if (work.get("design_stop") or d.get("deferred_criteria") or work.get("strategy", {}).get("unresolved")
                or (prepare and (d.get("scenarios") or work.get("plans")))):
            regroup = prepare and work.get("design_stop")
            _restore_rules(d)
            cycle["_work"] = dict(context=work["context"], requires=work.get("requires", []),
                                  quality=dict(summary=d["summary"], risks=d["risks"], questions=[],
                                               criteria=d["criteria"]))
            if regroup:
                _regroup_dialogues(cycle)
            controller_plan.reset(cycle, "保留需求分析、原文与业务决策，按补充授权重新核验测试设计")
        if cycle["status"] == "blocked":
            cycle.update(status="queued", _active=False)
    text = "用户已确认本周期同源写入和删除，仅限当前需求及其回归。"
    if prepare:
        text += "已允许新建独立测试会话和必要的合成准备消息。"
    if cycle.get("_grant_reads"):
        text += f"保留 {len(cycle['_grant_reads'])} 项已通过的只读结果，不重复执行。"
    cycle["_work"]["requires"] = [_event(db, cycle, text)]
    controller_plan.change(cycle, text)


def checkpoint(db, cycle, *, manual=False):
    """Called between complete design nodes, or after the read-only run is sealed."""
    receipt = cycle.pop("_pending_write_grant")
    if (not available(cycle) or any(receipt[k] != v for k, v in _scope(cycle).items())
            or store.stale(db, cycle)):
        if manual:
            raise Conflict("任务状态或授权范围已变化，请重新核对。")
        _event(db, cycle, "任务状态或授权范围已变化，补充授权未生效。")
        return
    # Do not let a rejected grant corrupt the worker's completed checkpoint.
    candidate = deepcopy(cycle)
    try:
        _apply(db, candidate, receipt["prepare_sessions"])
    except Conflict:
        if manual:
            raise
        _event(db, cycle, "未能核对已完成的场景与原文，补充授权未生效。")
        return
    cycle.update(candidate)


def pin_reads(cycle):
    """A partition may rebuild its rows without historical IDs. Pin by exact evidence."""
    work = cycle["_work"]
    if cycle["delegation"].get("deferred_criteria") and work["context"].get("_roots"):
        cycle["_grant_roots"] = work["context"]["_roots"]
    if not (prior := cycle.get("_grant_reads")):
        return
    by_source = {}
    for row, plan in zip(work["rows"], work["plans"], strict=True):
        by_source.setdefault(row["source"], []).append((row, plan))
    for case in prior:
        matches = [row for row, plan in by_source.get(case["basis"], [])
                   if row["content"] == case["content"]
                   and plan["steps"] == case["steps"] and not plan.get("environment")]
        if len(matches) != 1 or matches[0].get("case_id", case["case_id"]) != case["case_id"]:
            raise Conflict("已通过的只读用例无法唯一对应原计划，未启动写入。")
        matches[0].update({key: case[key] for key in ("case_id", "revision", "design_revision")})
    reused = sum(bool(row.get("case_id")) for row in work["rows"])
    cycle["delegation"].update(reused=reused, generated=len(work["rows"]) - reused)


def restore_reads(cycle):
    """The controller must see the preserved tasks as complete before scheduling."""
    if not (cases := cycle.pop("_grant_reads", None)):
        return
    previous, run = cycle["runs"][-2:]
    current = {row["case_id"]: row for row in cycle["cases"]}
    ids = {c["case_id"] for c in cases}
    parents = delegate_runtime.prerequisites(cycle)
    if (previous["build"] != run["build"] or previous["id"] != run["read_source_run"]
            or {r["case_id"] for r in previous["results"]} != ids
            or any(c["case_id"] not in current or not _read_only(current[c["case_id"]])
                   or set(parents.get(c["case_id"], {})) - ids
                   or any(current[c["case_id"]][k] != c[k] for k in (
                       "revision", "design_revision", "steps", "basis", "content")) for c in cases)):
        raise Conflict("只读证据与新计划不一致，未复用结果或执行写入。")
    run["results"] = [dict(result, source_run_id=previous["id"]) for result in previous["results"]]
    for task in run["plan"]["tasks"]:
        if task.get("case_id") in ids:
            task.update(status="done", reason="同一构建已验证，保留补授权前的只读证据")
    cycle.pop("_granted_read_runs", None)


def matches_evidence(cycle, run):
    """Only the preceding sealed read evidence may be carried into this supplemental scope."""
    if len(cycle["runs"]) < 2 or run["kind"] != "supplement":
        return False
    source = cycle["runs"][-2]
    if (run["read_source_run"] != source["id"] or not source["report"] or source["error"]
            or run["build"] != source["build"] or not source["finished_at"]):
        return False
    expected = {row["case_id"]: dict(row, source_run_id=source["id"]) for row in source["results"]}
    carried = {row["case_id"]: row for row in run["results"] if row.get("source_run_id")}
    cases = {case["case_id"]: case for case in cycle["cases"]}
    return (bool(expected) and len(expected) == len(source["results"]) and expected == carried
            and all(row["status"] == "passed" and cid in cases and _read_only(cases[cid])
                    for cid, row in carried.items()))
