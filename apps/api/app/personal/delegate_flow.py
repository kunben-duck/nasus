"""Evidence-backed preparation, bounded corrections and atomic execution handoff."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from . import (agent_service, cycle_execution as execution, cycle_store as store,
               delegate_binding, delegate_checks as checks, delegate_evidence, delegate_model as model, delegate_scope as scope,
               delegate_store as state, delegate_repair as repair, node_output, provider)
from .storage import Conflict, new_id


class Node:
    """The same run and dependency graph continue into execution and sign-off."""
    def __init__(self, service, cycle, role, title):
        self.service = service
        self.cycle = cycle
        self.ref = (new_id(), role, title)
        cycle.setdefault("_attempt_nodes", []).append(self.ref)
        with service.ws.transaction(write=True) as db:
            execution._start(db, cycle, self.ref, cycle["_work"].get("requires", []), title)

    def output(self, text, kind="progress"):
        with self.service.ws.transaction(write=True) as db:
            execution.event(db, self.cycle, *self.ref, kind, text)

    def call(self, function, *args, generator=False, **options):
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
                feedback = self.cycle["_work"].get("repair")
                if feedback and feedback["target"] != self.cycle["delegation"]["stage"]:
                    feedback = None
                return function(config, key, *args, explore=bool(self.cycle.get("explore")),
                                repair=feedback, **options)
            except provider.ModelError as exc:
                if isinstance(exc, provider.DraftError) and not exc.unknown:
                    raise provider.DraftError(recorder.safe(str(exc))[:300]) from None
                raise provider.ModelError(recorder.safe(str(exc))[:300], unknown=exc.unknown) from None

    def done(self, text):
        self.output(text, "activity.completed")
        return self.ref[0]


def _analysis(service, cycle, d, work, brief):
    if work.get("revise"):
        return _correct(service, cycle, d, work, brief)
    quality = Node(service, cycle, "analyst", "需求质量与风险评估")
    context = Node(service, cycle, "analyst", "历史覆盖与代码影响" if d["include_code"] else "历史用例覆盖")

    def collect():
        with service.ws.transaction() as db:
            evidence = scope.context(db, cycle["project_id"], brief, d["include_code"])
        context.output(f"找到 {len(evidence['history'])} 条相关已确认用例。" + evidence["code_summary"])
        return evidence, context.done("已核对项目内可用依据")

    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="nasus-coverage") as pool:
        history = pool.submit(collect)
        assessment = quality.call(model.quality, brief, linked=True)
        evidence, context_id = history.result()
    if work.get("required_evidence") and not assessment["questions"]:
        try:
            delegate_binding.retain(brief, assessment["acceptance"], work["required_evidence"])
        except ValueError as exc:
            raise provider.DraftError(str(exc)) from None
    d.update(**assessment, history_count=len(evidence["history"]), code_summary=evidence["code_summary"])
    pending = sum(item["verification"] == "pending" for item in d["acceptance"])
    quality.output(f"已定位 {len(d['acceptance'])} 项验收条件的原文证据，其中 {pending} 项需独立语义复核。")
    work.update(context=evidence, quality=assessment,
                requires=[quality.done(assessment["summary"]), context_id])
    if not d["questions"]:
        d["stage"] = "semantic" if pending else "planning"


def _sync_assessment(d, work):
    # A persisted checkpoint deserializes these two snapshots independently.
    d["criteria"] = [a["description"] for a in d["acceptance"]]
    work["quality"].update(criteria=d["criteria"], acceptance=d["acceptance"])
    if not d["questions"]:
        pending = any(a["verification"] == "pending" for a in d["acceptance"])
        d["stage"] = "semantic" if pending else "planning"


def _correct(service, cycle, d, work, brief):
    """Re-extract only disputed criteria. Keep all other decisions and identifiers."""
    analyst = Node(service, cycle, "analyst", "验收条件自主纠错")
    disputed = [a for a in d["acceptance"] if a.get("verdict") == "unsupported"]
    analyst.output("重新定位原文并修正 · " + "、".join(a["id"] for a in disputed))
    result = analyst.call(model.quality, brief, linked=True, revise=disputed)
    if result["questions"]:
        raise provider.DraftError("请把待确认的规则、对应证据和 needs_review 标记交给独立语义复核。")
    if len(result["acceptance"]) != len(disputed):
        raise provider.DraftError("请仅按原顺序修正待核对条件，不得新增或漏掉条件。")
    for old, new in zip(disputed, result["acceptance"], strict=True):
        try:
            delegate_binding.retain(brief, [new], [(p["start"], p["end"]) for p in old["evidence"]])
        except ValueError as exc:
            raise provider.DraftError(old["id"] + " " + str(exc)) from None
        new.update(id=old["id"], original_description=old.get("original_description", old["description"]),
                   correction_reason=old.get("correction_reason", old["reason"]))
        if old.get("relink") or old["description"] == new["description"]:
            new["verification"] = "pending"
        elif new["verification"] in ("exact", "normalized"):
            span = new["evidence"][0]
            try:
                # A broader quote may introduce a previously omitted operation.
                # Recheck that scope independently even for a verbatim draft.
                delegate_binding.retain(brief, [old], [(span["start"], span["end"])])
            except ValueError:
                new["verification"] = "pending"
            else:
                if not delegate_evidence.can_restore(brief, span):
                    new["verification"] = "pending"
                elif new["verification"] == "exact":
                    new.update(fallback=True, reason="已按完整原文重新核对")
        old.clear()
        old.update(new)
        analyst.output(old["id"] + (" · 已重新定位完整原文" if old.get("fallback") else " · 已修正条件并重新核对依据"))
    work.pop("revise")
    work["requires"] = [analyst.done("已修正待核对条件，保留其余验收依据")]
    _sync_assessment(d, work)


def _semantic(service, cycle, d, work, brief):
    reviewer = Node(service, cycle, "reviewer", "验收语义一致性复核")
    pending = [a for a in d["acceptance"] if a["verification"] == "pending"]
    batch = pending[:8]
    reviewer.output("逐项核对前提、限制范围和预期结果 · " + "、".join(a["id"] for a in batch))
    verdicts = reviewer.call(model.semantic, brief, batch)
    restore = []
    for item in batch:
        key = item["id"]
        result = verdicts[key]
        if result["verdict"] == "supported":
            try:
                delegate_evidence.verify_support(item)
            except ValueError as exc:
                result = dict(verdict="unsupported", reason=str(exc))
        reason = result["reason"]
        item.update(verdict=result["verdict"], reason=reason)
        if result["verdict"] == "clarify":
            item["issue_kind"] = result["issue_kind"]
            d["questions"].append(key + " " + reason)
            reviewer.output(key + " · 需要确认业务规则 · " + reason)
        elif result["verdict"] == "unsupported":
            reviewer.output(key + " · 草稿与原文不符 · " + reason)
            if result.get("relink"):
                item["relink"] = True
            elif span := delegate_evidence.original_span(brief, item):
                restore.append((item, span))
        else:
            item["verification"] = "semantic"
            reviewer.output(key + " · 语义一致 · " + reason)
    work["requires"] = [reviewer.done("需核对业务规则" if d["questions"] else f"已复核 {len(batch)} 项验收条件")]
    if restore and not d["questions"]:
        analyst = Node(service, cycle, "analyst", "验收条件原文回退")
        for item, span in restore:
            item.update(original_description=item.get("original_description", item["description"]),
                        correction_reason=item.get("correction_reason", item["reason"]),
                        description=span["text"], evidence=[span], fallback=True, verification="exact",
                        verdict="supported", reason="已用完整需求原文替换不一致的草稿")
            analyst.output(f"{item['id']} · 已恢复第 {span['start'] + 1} 至 {span['end']} 字的完整原文")
        work["requires"] = [analyst.done(f"已恢复 {len(restore)} 项验收条件，执行仍以原文为准")]
    _sync_assessment(d, work)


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
    if not d["questions"]:
        try:
            checks.check_plan_coverage(cycle, [*rows, *[dict(source=p["source"]) for p in plan["points"]]])
        except checks.NeedsInput as exc:
            raise repair.Revise("planning", str(exc)) from None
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
    try:
        checks.validate_batch(cycle, rows)
    except checks.NeedsInput as exc:
        raise repair.Revise("planning", str(exc)) from None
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
        report = reviewer.call(model.review, brief, rows, acceptance=d.get("acceptance"))
        try:
            prior = validation.result()
        except checks.NeedsInput as exc:
            raise repair.Revise("planning", str(exc)) from None
    d.update(review=report["summary"], questions=report.get("questions", []))
    if report.get("missingEvidence") and not d["questions"]:
        gaps = report["missingEvidence"]
        if any(brief.count(quote) != 1 for quote in gaps):
            raise provider.DraftError("复核提出的遗漏内容无法唯一定位，请逐字引用完整的原文。")
        locations = [(brief.index(quote), brief.index(quote) + len(quote)) for quote in gaps]
        ranges = "、".join(f"第 {start+1} 至 {end} 字" for start, end in locations)
        raise repair.Revise("analysis", f"验收条件遗漏原文 {ranges}。请保留已有覆盖并补全。", locations)
    if report["issues"] and not d["questions"]:
        raise repair.Revise("planning", "；".join(report["issues"]))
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


_HANDLERS = {"analysis": _analysis, "semantic": _semantic, "planning": _planning, "generation": _generation,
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
        if row.get("criterion_ids"):
            case["criterion_ids"] = row["criterion_ids"]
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
        repair.reserve(d, work)
        work["in_flight"] = True
        store.save(db, cycle, bump=False)
    stage = d["stage"]
    try:
        _HANDLERS[stage](service, cycle, d, work, state.requirement(cycle))
    except (repair.Revise, provider.DraftError) as exc:
        if isinstance(exc, provider.ModelError) and exc.unknown:
            raise
        target = exc.target if isinstance(exc, repair.Revise) else stage
        with service.ws.transaction(write=True) as db:
            # Rewind from the last durable checkpoint. Discard partially written
            # model drafts, never a user's concurrent pause or newer revision.
            current = execution._current(db, cycle)
            return repair.schedule(db, current, cycle.get("_attempt_nodes", []), target, str(exc),
                                   getattr(exc, "locations", ()))
    with service.ws.transaction(write=True) as db:
        current = execution._current(db, cycle)
        work["in_flight"] = False
        current.update(delegation=d, _work=work)
        if d["questions"]:
            state.block(db, current, "请确认以下业务规则，提交后 nasus 将重新评估并继续。", questions=d["questions"])
            return None
        if stage == "semantic":
            problems = [a["id"] + " " + a["reason"] for a in d["acceptance"] if a.get("verdict") == "unsupported"]
            if problems:
                work["revise"] = True
                return repair.schedule(db, current, [], "analysis", "；".join(problems), ())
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
