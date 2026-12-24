"""Bounded planning waves over an immutable, reviewed acceptance checklist."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed

from . import (case_quality, controller_plan, cycle_execution, cycle_store, delegate_acceptance,
               delegate_checks, delegate_clarify, delegate_decisions, delegate_design, delegate_model,
               delegate_repair, provider)
from .agent_generation import InvalidResult, PlanFormatError, UnboundPoints, UnsafeProposal
from .storage import Conflict

BATCH_SIZE = 8
WORKERS = 3


def _job(start, stop, requires):
    return dict(start=start, stop=stop, requires=requires, status="pending", attempts=0)


def _progress(cycle):
    d, work = cycle["delegation"], cycle["_work"]
    d["planning_batches"] = [
        dict(id=f"plan-{job['start'] + 1}-{job['stop']}",
             criteria=[c["id"] for c in d["acceptance"][job["start"]:job["stop"]]],
             status=job["status"], attempts=job["attempts"], points=len(job.get("plan", {}).get("points", [])),
             **{k: job[k] for k in ("activity_id", "issue") if k in job})
        for job in work["planning_jobs"]
    ]


def _snapshot(service, cycle, *, launching=False):
    """Only the coordinator writes checkpoints. Preserve a concurrent pause request."""
    d, work = cycle["delegation"], cycle["_work"]
    _progress(cycle)
    with service.ws.transaction(write=True) as db:
        current = cycle_execution._current(db, cycle)
        if launching and (current["status"] != "running" or service.stop.is_set()):
            return False
        current.update(delegation=d, _work=work)
        if "_skills" in cycle:
            current["runs"][-1]["plan"] = controller_plan.plan(cycle)
        cycle_store.save(db, current, bump=False)
    return True


def _request(node, job, brief, history, quality, groups):
    d = node.cycle["delegation"]
    section = slice(job["start"], job["stop"])
    cards = d["acceptance"][section]
    rules = d["criteria"][section]
    reviewed = [dict(id=card["id"], statement=card["statement"], index=i) for i, card in enumerate(cards)]
    node.output("仅设计 " + "、".join(card["id"] for card in cards) + "，逐项核对历史版本和原文。")
    context = dict(quality=dict(quality, criteria=rules), code=d["code_summary"], partitioned=True,
                   reviewed_conditions=reviewed, evidence_groups=[r for r in rules if r in groups])
    return node.call(delegate_model.plan, brief, history, context, generator=True)


def _single_jobs(start, stop, requires, field):
    # A JSON index identifies a proposal, not necessarily the AC at that index.
    # Only independent single-AC responses can establish a safe failure boundary.
    feedback = f"上批 {field['path']} 未通过校验。仅按本项原文重新设计，不返回执行指令。"
    return [dict(_job(i, i + 1, requires), field=field, feedback=feedback, retried=True, no_fallback=True)
            for i in range(start, stop)]


def _isolate(job, identity):
    reason = f"测试点字段 {job['field']['path']} 纠错后仍未通过校验，未采用该建议。"
    job.update(status="blocked", isolated=True, issue=reason)
    return f"{identity} · {reason} 保留其他独立场景。"


def split_failed(cycle, error):
    """Transfer an exhausted single planning request into the resumable wave scheduler."""
    d, work = cycle["delegation"], cycle["_work"]
    if error.unknown or not d.get("acceptance") or "case-repair" not in cycle.get("_skills", {}):
        raise error
    controller_plan.require(cycle, "case-repair")
    field = dict(path=error.path, category=error.category)
    jobs = _single_jobs(0, len(d["criteria"]), work["requires"], field)
    if len(jobs) == 1:
        job, = jobs
        job.update(attempts=2, activity_id=work["requires"][0])
        _isolate(job, d["acceptance"][0]["id"])
    work["planning_jobs"] = jobs
    work.pop("feedback", None)
    work.pop("output_limit", None)
    _progress(cycle)


def _failed(cycle, job, node, error, can_repair):
    d = cycle["delegation"]
    reason = "模型响应未知，未自动重发。" if getattr(error, "unknown", False) else str(error)[:240]
    job.update(status="blocked", issue=reason)
    if not isinstance(error, (InvalidResult, provider.OutputTruncated)):
        node.output(reason, "activity.unknown" if getattr(error, "unknown", False) else "activity.failed")
    if not can_repair or not isinstance(error, (InvalidResult, provider.OutputTruncated)) or error.unknown:
        return False
    if isinstance(error, InvalidResult) and not isinstance(error, (UnboundPoints, PlanFormatError)):
        job["no_fallback"] = True
        if not isinstance(error, UnsafeProposal):
            # Never hide a business objection, ambiguous decision or cross-batch reference.
            job["no_isolation"] = True
    label = f"第 {job['start'] + 1} 至 {job['stop']} 项"
    if isinstance(error, InvalidResult) and error.path:
        job["field"] = dict(path=error.path, category=error.category)
    # An unsafe proposal cannot be replaced by the ordinary read-only fallback,
    # even if the next reply has only a malformed points array.
    separate = isinstance(error, UnsafeProposal) or (
        isinstance(error, PlanFormatError) and error.path and (job.get("no_fallback") or cycle["allow_writes"]))
    if separate and job.get("retried") and not job.get("no_isolation"):
        if job["stop"] - job["start"] > 1:
            children = _single_jobs(job["start"], job["stop"], [job["activity_id"]], job["field"])
            jobs = cycle["_work"]["planning_jobs"]
            pos = jobs.index(job)
            jobs[pos:pos + 1] = children
            note = f"{label}的 {error.path} 纠错后仍未通过校验，仅拆分该批逐项核验。"
        else:
            note = _isolate(job, d["acceptance"][job["start"]]["id"])
    elif isinstance(error, provider.OutputTruncated) and job["stop"] - job["start"] > 1:
        # A truncated answer is never a plan. Split just this request and recheck both halves.
        mid = (job["start"] + job["stop"]) // 2
        children = [_job(job["start"], mid, [job["activity_id"]]), _job(mid, job["stop"], [job["activity_id"]])]
        for part in children:
            part.update({k: job[k] for k in ("no_fallback", "no_isolation", "field") if k in job})
        jobs = cycle["_work"]["planning_jobs"]
        pos = jobs.index(job)
        jobs[pos:pos+1] = children
        note = label + "回复截断，已将该批拆成两批，保留其他批次。"
    elif not job.get("retried"):
        feedback = ("上次输出被截断。只返回紧凑的完整 JSON，source 只填本批验收编号。"
                    if isinstance(error, provider.OutputTruncated) else reason)
        job.update(status="retrying", requires=[job["activity_id"]], retried=True, feedback=feedback)
        note = label + "仅重试当前批次。" + feedback
    elif isinstance(error, (UnboundPoints, PlanFormatError)) and not job.get("no_fallback") and not cycle["allow_writes"]:
        # Keep no text from the rejected proposal. The ordinary coverage pass will
        # reconstruct missing reads or route them to P14 strategy inference.
        job.update(status="fallback", plan=dict(points=[], questions=[], reuse=[], revisions=[]))
        note = label + "纠错后仍无有效新增点，已转入原文推导和独立复核。"
    else:
        return False
    d["repairs"].append(note)
    if "_skills" in cycle:
        controller_plan.change(cycle, note)
    return True


def _partition(service, cycle, brief, jobs):
    """One quarantined item cannot discard a peer's valid objection or approved history."""
    from .delegate_flow import Node

    d, work = cycle["delegation"], cycle["_work"]
    gaps = []
    for job in jobs:
        if not job.get("isolated"):
            continue
        identity = d["acceptance"][job["start"]]["id"]
        gaps.append(dict(criteria=[identity], code="planning_field", reason=job["issue"],
                         question=identity + " · " + job["issue"],
                         suggestion="查看设计节点的异常字段，修正模型输出后重新验证。"))
    work["requires"] = [job["activity_id"] if job["status"] == "completed" else job["requires"][0]
                        for job in jobs]
    node = Node(service, cycle, "generator", "核对独立批次与异常测试点")
    plan = merge(d, work, node)
    work["rows"] = delegate_checks.historical(plan, work["context"])
    questions = delegate_clarify.pending(d, plan["questions"], brief, node)
    work["requires"] = [node.done(f"隔离 {len(gaps)} 项异常测试点，保留其他批次的复核意见")]
    if questions:
        work["strategy"] = dict(remaining=[], unresolved=gaps, objections=[], revisited=[])
        delegate_decisions.queue(d, work, questions, resume="strategy")
        return
    delegate_design.partition(service, cycle, gaps)


def advance(service, cycle, brief):
    """One wave per scheduler tick. Completed siblings survive a pause, crash or blocked peer."""
    from .delegate_flow import Node

    d, work = cycle["delegation"], cycle["_work"]
    delegate_decisions.hydrate(d)
    if "planning_jobs" not in work:
        total = len(d["criteria"])
        setup = Node(service, cycle, "controller", "分配测试设计")
        deps = [setup.done(f"按 {total} 项验收条件分批，每批最多 {BATCH_SIZE} 项，最多 {WORKERS} 批并行")]
        work["planning_jobs"] = [_job(i, min(i + BATCH_SIZE, total), deps) for i in range(0, total, BATCH_SIZE)]
        work.pop("feedback", None)
        work.pop("output_limit", None)
    jobs = work["planning_jobs"]
    todo = [job for job in jobs if "plan" not in job and not job.get("isolated")][:WORKERS]
    if not todo:
        if any(job.get("isolated") for job in jobs):
            _partition(service, cycle, brief, jobs)
            return False
        return True
    can_repair = "case-repair" in cycle.get("_skills", {})
    if can_repair:
        controller_plan.require(cycle, "case-repair")
    groups = delegate_acceptance.sources(d)
    wave, errors = [], []
    # Restore untouched counters and dependencies if pause won before dispatch.
    before = [job.copy() for job in todo]
    for job in todo:
        # Node.call consumes feedback and writes its local dependencies on failure.
        # Each worker must have its own work dictionary, never its siblings' cursor.
        local = dict(requires=job["requires"], feedback=job.get("feedback", ""))
        if job.get("activity_id") and job["status"] != "retrying":
            local["requires"] = [job["activity_id"]]
        cards = d["acceptance"][job["start"]:job["stop"]]
        label = "测试点设计 · " + cards[0]["id"]
        if len(cards) > 1:
            label += " 至 " + cards[-1]["id"]
        if job["attempts"]:
            label += f" · 重试 {job['attempts']}"
        node = Node(service, dict(cycle, _work=local), "generator", label)
        job.update(status="running", attempts=job["attempts"] + 1, activity_id=node.ref[0])
        job.pop("issue", None)
        wave.append((job, node))
    if not _snapshot(service, cycle, launching=True):
        for (job, node), prior in zip(wave, before, strict=True):
            node.output("已暂停，未向模型发送本批。", "activity.stopped")
            job.clear()
            job.update(prior)
        _snapshot(service, cycle)
        return False
    with ThreadPoolExecutor(max_workers=len(wave), thread_name_prefix="nasus-planning") as pool:
        futures = {pool.submit(_request, node, job, brief, work["context"]["history"], work["quality"], groups):
                   (job, node) for job, node in wave}
        for future in as_completed(futures):
            job, node = futures[future]
            error = future.exception()
            if error is not None:
                # A third-party failure must not leak details or erase already billed peers.
                if not isinstance(error, (provider.ModelError, Conflict)):
                    error = provider.ModelError("本批设计中断，结果未知。", unknown=True)
                if not _failed(cycle, job, node, error, can_repair):
                    if isinstance(error, InvalidResult) and error.path:
                        node.diagnostic(error.path, error.category, "blocked",
                                        "本批校验失败，已保留通过校验的其他批次。")
                    errors.append(error)
                else:
                    control = Node(service, dict(cycle, _work=dict(requires=[node.ref[0]])), "controller", "分批自动纠错")
                    if isinstance(error, InvalidResult) and error.path:
                        if job.get("isolated") or job["status"] == "fallback":
                            control.diagnostic(error.path, error.category, "isolated", d["repairs"][-1])
                        else:
                            control.diagnostic(error.path, error.category, "retry",
                                               "仅纠正本批字段，保留其他批次的结果。")
                    dependency = control.done(d["repairs"][-1])
                    for part in jobs:
                        if part is job or part["requires"] == [node.ref[0]]:
                            part["requires"] = [dependency]
            else:
                plan = future.result()
                job.update(plan=plan, status="completed")
                if field := job.get("field"):
                    node.diagnostic(field["path"], field["category"], "recovered",
                                    "本批字段校验通过，仍需核对原文、覆盖与执行授权。")
                for point in plan["points"]:
                    node.output("新增测试点 · " + point["title"][:160])
                node.done(f"新增 {len(plan['points'])} 项，复用 {len(plan['reuse'])} 条，"
                          f"修订 {len(plan['revisions'])} 条，待复核问题 {len(plan['questions'])} 项")
            _snapshot(service, cycle)
    if errors:
        # Do not let the outer generic format retry re-send a failed wave.
        error = next((e for e in errors if getattr(e, "unknown", False)), errors[0])
        raise provider.ModelError(str(error), unknown=getattr(error, "unknown", False))
    # Merge only on the next tick, after freshness and pause checks.
    return False


def merge(d, work, node):
    """Stable order is independent of completion time. Never let two workers edit one scenario."""
    jobs = work.pop("planning_jobs")
    plan = dict(points=[], questions=[], reuse=[], revisions=[])
    titles, unique = set(), set()
    history = {r["case_id"]: r["content"] for r in work["context"]["history"]}
    decisions = {}
    ids = {rule: card["id"] for rule, card in zip(d["criteria"], d["acceptance"], strict=True)}
    for job in jobs:
        if job.get("isolated"):
            continue
        result = job["plan"]
        plan["questions"].extend(result["questions"])
        for point in result["points"]:
            title, source = point["title"], point["source"]
            key = case_quality.normalized(title), source
            if key in unique:
                continue
            unique.add(key)
            identity = ids[source]
            name = title
            index = 1
            while case_quality.normalized(name) in titles:
                name = f"{title[:1960]} · {identity} · {index}"
                index += 1
            titles.add(case_quality.normalized(name))
            plan["points"].append(dict(title=name, source=source))
        for kind in ("reuse", "revisions"):
            for item in result[kind]:
                original = history[item["case_id"]]
                key = (original["precondition"].strip(), tuple(s["action"] for s in original["steps"]))
                decisions.setdefault(key, []).append((kind, item))
    for group in decisions.values():
        if len(group) == 1:
            kind, item = group[0]
            plan[kind].append(item)
            continue
        # A contested historical choice cannot be made by arrival order.
        affected = [ids[item["source"]] for _, item in group]
        message = "、".join(affected) + " 引用了相同的历史操作，已取消重复引用，按各自原文核对。"
        delegate_repair.note(d, node, message)
        outcomes = {tuple(s["expected"] for s in item.get("content", history[item["case_id"]])["steps"])
                    for _, item in group}
        if len(outcomes) > 1:
            plan["questions"].append("、".join(affected) + " 对同一前置条件和操作给出了不同预期，请核对适用规则。")
    plan["questions"] = list(dict.fromkeys(plan["questions"]))
    return plan
