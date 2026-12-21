"""P5 design nodes and the atomic handoff to the existing cycle executor."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from . import (agent_service, cycle_execution as execution, cycle_store as store,
               delegate_checks as checks, delegate_model as model, delegate_scope as scope,
               delegate_store as state, node_output, provider)
from .storage import Conflict, new_id


class Node:
    """The same run and dependency graph continue into execution and sign-off."""
    def __init__(self, service, cycle, role, title):
        self.service = service
        self.cycle = cycle
        self.ref = (new_id(), role, title)
        with service.ws.transaction(write=True) as db:
            execution._start(db, cycle, self.ref, cycle["_work"].get("requires", []), title)

    def output(self, text, kind="progress"):
        with self.service.ws.transaction(write=True) as db:
            execution.event(db, self.cycle, *self.ref, kind, text)

    def call(self, function, *args, generator=False):
        ref = self.cycle["_generator" if generator else "_model"]
        with self.service.ws.transaction() as db:
            config = agent_service.load_model(db, ref)
        key = self.service.ws.model_keys.get(ref)
        if not key:
            raise Conflict("请在模型设置中检查凭据。")

        def emit(**fields):
            if fields["kind"] == "progress":
                self.output(fields["text"])
        recorder = node_output.Recorder(self.ref[0], emit)
        recorder.protect(key)
        with recorder.bind():
            try:
                return function(config, key, *args, explore=bool(self.cycle.get("explore")))
            except provider.ModelError as exc:
                raise provider.ModelError(recorder.safe(str(exc))[:300], unknown=exc.unknown) from None

    def done(self, text):
        self.output(text, "activity.completed")
        return self.ref[0]


def _analysis(service, cycle, d, work, brief):
    quality = Node(service, cycle, "analyst", "需求质量与风险评估")
    context = Node(service, cycle, "analyst", "历史覆盖与代码影响" if d["include_code"] else "历史用例覆盖")

    def collect():
        with service.ws.transaction() as db:
            evidence = scope.context(db, cycle["project_id"], brief, d["include_code"])
        context.output(f"找到 {len(evidence['history'])} 条相关已确认用例。" + evidence["code_summary"])
        return evidence

    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="nasus-coverage") as pool:
        history = pool.submit(collect)
        assessment = quality.call(model.quality, brief)
        evidence = history.result()
    d.update(**assessment, history_count=len(evidence["history"]), code_summary=evidence["code_summary"])
    work.update(context=evidence, quality=assessment,
                requires=[quality.done(assessment["summary"]), context.done("已核对项目内可用依据")])
    if not d["questions"]:
        d["stage"] = "planning"


def _planning(service, cycle, d, work, brief):
    planner = Node(service, cycle, "generator", "测试点设计与历史复用")
    plan = planner.call(model.plan, brief, work["context"]["history"],
                        dict(quality=work["quality"], code=d["code_summary"]), generator=True)
    d["questions"] = plan["questions"]
    d["points"] = [point["title"] for point in plan["points"]]
    rows = checks.historical(plan, work["context"])
    d["points"].extend(r["point"] for r in rows)
    d["reused"], d["generated"] = len(plan["reuse"]), len(plan["revisions"])
    if d["points"]:
        planner.output("、".join(d["points"])[:1500])
    work.update(rows=rows, points=plan["points"], cursor=0,
                requires=[planner.done(f"规划 {len(d['points'])} 个测试点 · 复用 {d['reused']} 条")])
    if not d["questions"]:
        d["stage"] = "generation" if plan["points"] else "review"


def _generation(service, cycle, d, work, brief):
    start = work["cursor"]
    points = work["points"][start:start + 3]
    batch = Node(service, cycle, "generator", f"用例生成 · 第 {start // 3 + 1} 批")
    result = batch.call(model.generate, points,
                        dict(requirement=brief, history=work["context"]["history"],
                             previous=[r["content"]["title"] for r in work["rows"]]), generator=True)
    rows = [dict(point=p["title"], source=p["source"], content=case)
            for p, cases in zip(points, result, strict=True) for case in cases]
    if len(work["rows"]) + len(rows) > 50:
        raise checks.NeedsInput("生成范围超过 50 条，请拆分需求或明确本轮范围。")
    work["rows"].extend(rows)
    work["cursor"] += len(points)
    d["generated"] += len(rows)
    for row in rows:
        batch.output("已起草 · " + row["content"]["title"])
    work["requires"] = [batch.done(f"本批 {len(rows)} 条，等待独立复核")]
    if work["cursor"] == len(work["points"]):
        d["stage"] = "review"


def _review(service, cycle, d, work, brief):
    rows = work["rows"]
    checks.validate_batch(cycle, rows)
    reviewer = Node(service, cycle, "reviewer", "独立用例质量与覆盖复核")
    validator = Node(service, cycle, "analyst", "操作依据与授权核对")

    def local():
        for i, row in enumerate(rows, 1):
            validator.output(f"核对第 {i}/{len(rows)} 条 · {row['point']}")
            # No browser or business request in this phase.
            checks.check_source(cycle, row)
        return validator.done("原文、数据和断言依据已核对")

    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="nasus-evidence") as pool:
        validation = pool.submit(local)
        report = reviewer.call(model.review, brief, rows)
        prior = validation.result()
    d.update(review=report["summary"], questions=report["issues"])
    work.update(requires=[prior, reviewer.done(d["review"])], plans=[])
    if not d["questions"]:
        d["stage"] = "admission"


def _compile(service, cycle, d, work, brief):
    index = len(work["plans"])
    row = work["rows"][index]
    node = Node(service, cycle, "analyst", f"执行计划核验 · {index + 1}/{len(work['rows'])}")
    plan = checks.compile_case(service.ws, cycle, row, node.output)
    work["plans"].append(plan)
    label = "浏览器" if plan["auto_ui"] else "接口"
    work.setdefault("compiled", []).append(node.done(f"{label} · {len(plan['steps'])} 步 · " + row["point"]))


_HANDLERS = {"analysis": _analysis, "planning": _planning, "generation": _generation,
             "review": _review, "admission": _compile}


def _publish(db, cycle):
    """No user input, model call or browser I/O while publishing and binding the complete scope."""
    d, work = cycle["delegation"], cycle["_work"]
    run = cycle["runs"][-1]
    node = (new_id(), "reviewer", "复核通过 · 自动纳入")
    execution._start(db, cycle, node, work["compiled"], "固定需求、用例和执行计划版本")
    scope.validate(db, cycle["project_id"], work["context"])
    refs = scope.publish(db, cycle["project_id"], d["design_id"], d["design_revision"],
                         state.requirement(cycle), work["rows"], cycle["id"])
    store.bind(db, cycle, refs, browser_authorized=cycle["browser_authorized"])
    for case, row, plan in zip(cycle["cases"], work["rows"], work["plans"], strict=True):
        if case["content"] != row["content"]:
            raise Conflict("纳入内容已变化，请重新核对。")
        case.update(plan, basis=row["source"], reused=bool(row.get("case_id")))
        if row.get("based_on"):
            case["based_on"] = row["based_on"]
        payload = dict(**case["content"], id=case["case_id"], number=case["number"], point=row["point"],
                       version=case["revision"], state="confirmed")
        execution.event(db, cycle, *node, "case.updated", "复用历史用例" if case["reused"] else "nasus 自动纳入", payload)
    run.update(case_ids=[r.case_id for r in refs], admission=node[0])
    d["stage"] = "execution"
    cycle.pop("_work")
    text = f"本需求共 {len(refs)} 条用例 · 新增 {d['generated']} 条 · 复用 {d['reused']} 条"
    execution.event(db, cycle, *node, "activity.completed", text)
    store.record(cycle, text, run_id=run["id"])


def _tick(service, snapshot):
    with service.ws.transaction(write=True) as db:
        if not execution._checkpoint(db, snapshot):
            return None
        cycle = execution._current(db, snapshot)
        if reason := store.stale(db, cycle):
            cycle["stale_reason"] = reason
            state.block(db, cycle, reason)
            return None
        if service.stop.is_set():
            cycle.update(status="queued", _active=False)
            store.save(db, cycle)
            return None
        d, work = cycle["delegation"], cycle["_work"]
        if d["stage"] == "admission" and len(work["plans"]) == len(work["rows"]):
            _publish(db, cycle)
            store.save(db, cycle)
            return cycle
        # Persist the request boundary before any model I/O. An unclean restart
        # must not silently resubmit an in-flight, potentially billable request.
        work["in_flight"] = True
        store.save(db, cycle, bump=False)
    _HANDLERS[d["stage"]](service, cycle, d, work, state.requirement(cycle))
    with service.ws.transaction(write=True) as db:
        current = execution._current(db, cycle)
        work["in_flight"] = False
        current.update(delegation=d, _work=work)
        if d["questions"]:
            state.block(db, current, "需补充信息或核对复核意见，未启动测试。", questions=d["questions"])
            return None
        store.save(db, current, bump=False)
    return current


def advance(service, snapshot):
    """Advance completed checkpoints until a business decision or execution handoff."""
    cycle = snapshot
    try:
        while cycle and state.preparing(cycle):
            cycle = _tick(service, cycle)
        return cycle
    except (Conflict, provider.ModelError) as exc:
        unknown = isinstance(exc, provider.ModelError) and exc.unknown
        message = "模型响应未知，可能已计费。未自动重试。" if unknown else str(exc)[:400]
        with service.ws.transaction(write=True) as db:
            current = execution._current(db, snapshot)
            current["stale_reason"] = store.stale(db, current)
            state.block(db, current, current["stale_reason"] or message, unknown=unknown,
                        questions=[message] if isinstance(exc, checks.NeedsInput) else [])
        return None
