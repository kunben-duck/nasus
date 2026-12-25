"""Execute a frozen plan in dependency order and publish each observation immediately."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from threading import Lock

from . import (case_output, controller_actions, controller_loop, controller_plan, cycle_business, cycle_events,
               cycle_experience, cycle_frames, cycle_login, cycle_quality, cycle_schedule, cycle_store as store,
               cycle_ui, delegate_runtime, model_logs, node_output)
from .storage import Conflict, new_id


def event(db, cycle, node, role, label, kind, text="", payload=None):
    run_id = cycle["runs"][-1]["id"]
    safe = node_output.Recorder("", None).safe
    cycle_events.append(db, cycle["id"], run_id, activity_id=node,
                        parent_activity_id=None if node == run_id else run_id,
                        role=role, label=safe(label), kind=kind, text=safe(text),
                        item_id=(payload or {}).get("id", ""),
                        detail=node_output.safe_json(payload) if payload else "")


def model_scope(ws, cycle, node, model_id="", *, source="cycle"):
    # Use the same keys as cycle_events.append, including after a retry,
    # regression or resume. Bind inside each worker, never on the scheduler.
    run_id = cycle["runs"][-1]["id"]
    activity, role, label = node
    return model_logs.bind(ws, source=source, project_id=cycle["project_id"], task_id=cycle["id"],
                           turn_id=run_id, run_id=run_id, activity_id=activity,
                           role=role, label=label, model_id=model_id)


def _start(db, cycle, node, requires, text):
    source = {"id": node[0], "source": "playwright"} if node[1] == "browser" else None
    event(db, cycle, *node, "activity.started", text, source)
    if requires:
        event(db, cycle, *node, "activity.dependencies", f"关联 {len(requires)} 项前置活动",
              {"requires": requires})


def _current(db, cycle):
    return store.get(db, cycle["project_id"], cycle["id"])


def _checkpoint(db, cycle):
    # Pause only between complete cases. In-flight steps (including writes)
    # always finish once, even if the pause command races the HTTP response.
    current = _current(db, cycle)
    if current["status"] != "paused":
        return current
    run_id = current["runs"][-1]["id"]
    current["_active"] = False
    event(db, current, run_id, "controller", "nasus", "activity.waiting", "已暂停，保留本轮已完成的结果")
    store.save(db, current, bump=False)
    return None


def _invoke(cycle, skill, legacy, *args):
    if "_skills" not in cycle:
        return legacy(*args)
    return controller_plan.invoke(cycle, skill, *args)


def _prepare(service, cycle, case, requires):
    """Plan once per case version. Re-resolve controls, never re-plan an approved regression."""
    from . import cycle_planning
    node = (new_id(), "analyst", "用例理解 · " + case["number"])
    with service.ws.transaction(write=True) as db:
        if _current(db, cycle)["status"] != "running":
            return None
        _start(db, cycle, node, requires, "逐条核对操作、测试数据和预期结果")

    def notify(text):
        with service.ws.transaction(write=True) as db:
            event(db, cycle, *node, "progress", text)

    run_id = cycle["runs"][-1]["id"]
    if case.get("plan_error") and case.get("_plan_run") == run_id:
        # A pause may land between interpretation and the first browser step.
        # Resuming the same run must not retry a potentially billed request.
        steps, source, reason = [], "unresolved", case["plan_error"]
    else:
        # A case number can have been imported. Only log the fixed stage name.
        with model_scope(service.ws, cycle, (node[0], node[1], "用例理解"), cycle.get("_model", "")):
            steps, source, reason = cycle_planning.prepare(service.ws, cycle, case, notify)
    with service.ws.transaction(write=True) as db:
        current = _current(db, cycle)
        saved = next(c for c in current["cases"] if c["case_id"] == case["case_id"])
        if not saved["steps"]:
            saved.update(steps=steps, plan_source=source, plan_error=reason, _plan_run=run_id)
        if steps:
            checks = sum(step["action"].startswith("expect_") for step in steps)
            mode = "沿用已核对计划" if case["steps"] else ("模型辅助理解" if source == "model" else "本机理解")
            event(db, cycle, *node, "activity.completed",
                  f"{mode} · {len(steps) - checks} 个操作 · {checks} 项断言。执行时重新识别页面控件。")
        else:
            event(db, cycle, *node, "activity.blocked", reason)
        store.save(db, current, bump=False)
    return saved, [node[0]]


def _case(service, cycle, case, requires, instances=None):
    if service.stop.is_set():
        return None
    cid = case["case_id"]
    blocked = delegate_runtime.blocked(cycle, cid)
    browser = cycle_ui.browser_case(case)
    instance = None
    if not blocked:
        try:
            instance = cycle_schedule.instance(cycle, case)
            if instance and (instances is None or not controller_actions.partial_access(
                    cycle, case.get("basis"), case["steps"])):
                blocked = "未确认本轮独立测试会话和写入授权，未操作页面。"
        except Conflict as exc:
            blocked = str(exc)
    if browser and not cycle.get("browser_authorized") and not blocked:
        raise Conflict("缺少浏览器操作授权。")
    if cycle.get("login_required") and not blocked:
        # A resumed task may still refer to a window lost on restart or
        # rebound by another cycle. Check before any billable interpretation.
        try:
            service.logins.require(cycle["project_id"], cycle["origin"], cycle["_login_id"])
        except cycle_login.LoginRequired as exc:
            exc.case_id = cid
            exc.diagnostic.setdefault("write_uncertain", False)
            raise
    if case.get("auto_ui") and not blocked:
        prepared = _prepare(service, cycle, case, requires)
        if not prepared or service.stop.is_set():
            return None
        case, requires = prepared
    label = case["number"]
    if cycle.get("delegation"):
        label += " · " + case["content"]["title"][:60]
    node = ((new_id(), "browser", "浏览器 · " + label) if browser else
            (new_id(), "executor", "执行 · " + label))
    if blocked:
        node = (new_id(), "controller", "依赖未满足 · " + label)
    with service.ws.transaction(write=True) as db:
        if db.execute("SELECT status FROM test_cycles WHERE id=?", (cycle["id"],)).fetchone()[0] != "running":
            return None
        # The approved version may have changed while the planner was running.
        changed = store.stale(db, cycle) if case.get("auto_ui") or cycle.get("batch_id") else ""
        _start(db, cycle, node, requires, blocked or case["content"]["title"])
        if blocked:
            result = dict(case_id=cid, status="unverified", summary=blocked, steps=[], duration_ms=0)
            _record_result(db, cycle, node, result, "blocked")
            return node[0]
        data = dict(**case["content"], id=cid, number=case["number"], point=case["point"],
                    state="confirmed", version=case["revision"])
        event(db, cycle, *node, "case.updated", "按已确认版本执行", data)
        script = dict(id=cid, title=data["title"], language="gherkin", version=data["version"],
                      before="", after=case_output._feature(data))
        description = "场景说明 · 按已授权浏览器步骤执行" if browser else "场景说明 · 实际按已授权接口步骤执行"
        if case.get("auto_ui"):
            description = "场景说明 · 依据已确认用例逐步识别控件并验证预期"
        event(db, cycle, *node, "script.updated", description, script)

    def frame(meta, jpeg):
        with service.ws.transaction(write=True) as db:
            cycle_frames.append(db, cycle["id"], cycle["runs"][-1]["id"], node[0], node[2], meta, jpeg)

    completed_steps = 0

    def progress(evidence):
        nonlocal completed_steps
        completed_steps = evidence["index"]
        with service.ws.transaction(write=True) as db:
            event(db, cycle, *node, "execution.step", evidence["actual"], evidence)

        if service.stop.is_set() and evidence["index"] < len(case["steps"]):
            # Do not send later steps (particularly writes) after desktop exit.
            raise InterruptedError("cycle stopped")

    def ui_event(text):
        with service.ws.transaction(write=True) as db:
            event(db, cycle, *node, "progress", f"页面恢复 · {text}")

    def decision_event(text):
        with service.ws.transaction(write=True) as db:
            event(db, cycle, *node, "progress", f"UI 主控 · {text}")

    def prepare_event(text):
        # Never include a browser marker, route, title or the test data in an event.
        with service.ws.transaction(write=True) as db:
            event(db, cycle, *node, "progress", f"环境准备 · {instance} · {text}")

    if service.stop.is_set():
        raise InterruptedError("cycle stopped")
    experience = None
    if changed or (case.get("auto_ui") and not case["steps"]):
        result = dict(case_id=cid, status="unverified", summary=changed or case["plan_error"], steps=[], duration_ms=0)
    else:
        skill, action = (("ui-automation", controller_actions.run_ui) if browser else
                         ("api-testing", controller_actions.run_http))
        if instance:
            # Runtime-only callbacks and mappings cannot enter a stored snapshot.
            case = {**case, "_instances": instances, "_prepare_event": prepare_event}
        if browser and case.get("auto_ui"):
            experience = cycle_experience.Experience.load(service.ws, cycle)
            case = {**case, "_ui_experience": experience, "_ui_event": ui_event,
                    "_decision_event": decision_event}
        try:
            log = (model_scope(service.ws, cycle, (node[0], node[1], "浏览器执行"), source="ui")
                   if browser and case.get("auto_ui") and cycle.get("ui_agent") else nullcontext())
            with log:
                result = _invoke(cycle, skill, action, service, cycle, case, progress, frame)
        except cycle_login.LoginRequired as exc:
            exc.case_id = cid
            # A later read may report no write of its own. The entire case
            # resumes at step one, so include any earlier mutating step.
            if not browser:
                exc.diagnostic["step"] = min(completed_steps + 1, len(case["steps"]))
            previous = case["steps"][:completed_steps]
            wrote = cycle_business.requires_write(previous) if browser else any(s["method"] != "GET" for s in previous)
            if wrote:
                exc.diagnostic["write_uncertain"] = True
            raise
    if result["case_id"] != cid:
        raise Conflict("用例执行结果与本轮授权编号不一致。")
    status = {"passed": "completed", "failed": "failed", "unverified": "unknown"}[result["status"]]
    with service.ws.transaction(write=True) as db:
        _record_result(db, cycle, node, result, status)
    if experience is not None and cycle_quality._result(case, result)[0] == "passed":
        experience.save(service.ws)
    return node[0]


def _record_result(db, cycle, node, result, status):
    current = _current(db, cycle)
    run = current["runs"][-1]
    run["results"].append(result)
    run.setdefault("activities", {})[result["case_id"]] = node[0]
    if "_skills" in current:
        controller_plan.observe(current, result)
    event(db, current, *node, "execution.result", result["summary"])
    event(db, current, *node, "activity." + status, result["summary"])
    store.save(db, current, bump=False)


def _writes(case, allow_writes):
    return allow_writes if cycle_ui.browser_case(case) else any(step["method"] != "GET" for step in case["steps"])


def _batches(cases, priority, allow_writes=False, *, max_batch=3):
    # Reproduce previous failures first. Never overlap a mutation with other cases.
    for first in (True, False):
        batch = []
        for case in cases:
            if (case["case_id"] in priority) != first:
                continue
            write = _writes(case, allow_writes)
            if batch and write:
                yield batch
                batch = []
            batch.append(case)
            if write or len(batch) == max_batch:
                yield batch
                batch = []
        if batch:
            yield batch


def _planned_batch(current, parallelism):
    """A controller may reorder the remaining work, never change or replay a case."""
    run = current["runs"][-1]
    done = {result["case_id"] for result in run["results"]}
    pending = {case["case_id"]: case for case in current["cases"] if case["case_id"] not in done}
    requested = controller_plan.next_batch(current)
    if not requested and not pending:
        return []
    ids = [item["case_id"] for item in requested]
    if (not ids or len(ids) > parallelism or len(ids) != len(set(ids))
            or any(cid not in pending or cid not in run["case_ids"] for cid in ids)):
        raise Conflict("调度批次与本轮授权范围或已完成记录不一致，已停止执行。")
    batch = [pending[cid] for cid in ids]
    if len(batch) > 1 and (current["allow_writes"] or any(_writes(case, False) for case in batch)):
        parents = delegate_runtime.prerequisites(current)
        if (not cycle_schedule.enabled(current) or cycle_schedule.batch(current, batch, parallelism) != batch
                or any(set(parents.get(cid, {})).intersection(ids) for cid in ids)):
            raise Conflict("并行用例未绑定独立的授权实例，已停止执行。")
    return batch


def _verify(service, cycle, check_build, requires, label):
    node = (new_id(), "executor", label)
    with service.ws.transaction(write=True) as db:
        _start(db, cycle, node, requires, "核对版本与授权范围")
    error = ""
    try:
        if service.stop.is_set():
            raise Conflict("运行被中断，请核对执行记录。")
        if cycle["stale_reason"]:
            raise Conflict(cycle["stale_reason"])
        detected = check_build(cycle)
        if detected and cycle.get("_bind_build"):
            # The first probe is outside SQLite. Bind its result to this run
            # before any UI case starts; all subsequent probes must agree.
            with service.ws.transaction(write=True) as db:
                current = _current(db, cycle)
                for item in (current, cycle):
                    item.update(build=detected, _bind_build=False)
                    item["runs"][-1]["build"] = detected
                store.record(current, "已绑定环境构建 · " + detected, run_id=current["runs"][-1]["id"])
                store.save(db, current, bump=False)
    except Conflict as exc:
        error = str(exc)
    with service.ws.transaction(write=True) as db:
        text = "已验证环境构建" if cycle["build_path"] else "采用人工声明的构建，未配置探测"
        if cycle.get("build_source") == "unknown":
            text = "未配置版本探测，本次构建标识仅用于区分运行。"
        event(db, cycle, *node, "activity.blocked" if error else "activity.completed", error or text)
    return node[0], error


def _review(service, cycle, run):
    from . import cycle_reviews

    nodes, lock = [], Lock()

    def emit(**fields):
        with service.ws.transaction(write=True) as db:
            cycle_events.append(db, cycle["id"], run["id"], **fields)
        if fields["kind"] == "activity.started":
            with lock:
                nodes.append(fields["activity_id"])

    return cycle_reviews.review(service.ws, cycle, run, emit), nodes


def execute(service, cycle, check_build):
    run = cycle["runs"][-1]
    check, error = _verify(service, cycle, check_build, [run["admission"]] if run.get("admission") else [], "执行前检查")
    requires = [check, *run.get("activities", {}).values()]
    if not error:
        # A signed-in run owns one interactive tab. Never queue another authorized
        # operation behind an expired login or overlap that tab across cases.
        parallelism = 1 if cycle.get("login_required") else 3
        instances = cycle_schedule.acquire(service, cycle) if cycle_schedule.enabled(cycle) else None
        legacy = None
        if "_skills" not in cycle:
            completed = {r["case_id"] for r in run["results"]}
            remaining = [case for case in cycle["cases"] if case["case_id"] not in completed]
            legacy = _batches(remaining, run["priority"], cycle["allow_writes"], max_batch=parallelism)
        with ThreadPoolExecutor(max_workers=parallelism, thread_name_prefix="cycle-case") as pool:
            while True:
                if legacy is not None:
                    batch = next(legacy, None)
                    if batch is None:
                        break
                with service.ws.transaction(write=True) as db:
                    current = _checkpoint(db, cycle)
                    if not current:
                        cycle_schedule.suspend(service, cycle, instances)
                        return
                    reason = store.stale(db, current)
                    if service.stop.is_set() or reason:
                        error = reason or "运行被中断，请先核对执行结果再手动重试。"
                        break
                    if legacy is None:
                        try:
                            batch = _planned_batch(current, parallelism)
                        except Conflict as exc:
                            error = str(exc)
                            break
                        if not batch:
                            break
                        controller_plan.begin_batch(current, batch)
                        controller_loop.record(current, "执行用例", "只调度本轮未完成且依赖已核对的用例",
                                               "、".join(case["number"] for case in batch))
                        if instances is not None:
                            names = "、".join(case["number"] for case in batch)
                            mode = "并行" if len(batch) > 1 else "单独"
                            event(db, current, run["id"], "controller", "nasus", "progress",
                                  f"按实例核对依赖后{mode}调度 · {names}")
                        store.save(db, current, bump=False)
                # Keep the actual business edges in the live replay even if two
                # dependency levels are separated by other scheduling waves.
                parents = delegate_runtime.prerequisites(current)
                activities = current["runs"][-1].get("activities", {})
                jobs = []
                for case in batch:
                    refs = [activities[c] for c in parents.get(case["case_id"], {}) if c in activities]
                    # Resource scheduling is driven by actual prerequisites, not
                    # a dependency on every unrelated node in the previous wave.
                    base = [check] if instances is not None else requires
                    deps = list(dict.fromkeys([*base, *refs]))
                    jobs.append(pool.submit(_case, service, current, case, deps, instances))
                done = [job.result() for job in jobs]
                requires = [node for node in done if node] or requires
                if None in done:
                    # A brief pause may have been resumed while this batch was starting.
                    with service.ws.transaction(write=True) as db:
                        current = _checkpoint(db, cycle)
                        if not current:
                            cycle_schedule.suspend(service, cycle, instances)
                            return
                        if service.stop.is_set():
                            error = "本轮中断，请先核对执行结果。"
                            break
                        current.update(status="queued", _active=False)
                        cycle_schedule.suspend(service, cycle, instances)
                        store.save(db, current)
                        return
        if instances is not None:
            with service.ws.transaction() as db:
                activities = _current(db, cycle)["runs"][-1].get("activities", {})
                requires = [check, *activities.values()]
        if not error and cycle["build_path"]:
            check, error = _verify(service, cycle, check_build, requires, "执行后检查")
            requires = [check]

    with service.ws.transaction(write=True) as db:
        current = _checkpoint(db, cycle)
        if not current:
            return
        run = current["runs"][-1]
        current["stale_reason"] = store.stale(db, current)
        run.update(error=error, triage_id=new_id())
        node = (run["triage_id"], "triage", "缺陷判定")
        _start(db, current, node, requires, "核对本轮断言、未验证项和既有缺陷")
        failures = sum(r["status"] == "failed" for r in run["results"])
        event(db, current, *node, "activity.completed", error or f"本轮 {failures} 条断言失败，按用例和步骤核对")
        if "_skills" in current:
            controller_plan.finishing(current, error)
            store.save(db, current, bump=False)
    notes, reviewers = [], []
    if current["parallel_review"] and not error and not current["stale_reason"] and not service.stop.is_set():
        notes, reviewers = _invoke(current, "parallel-review", _review, service, current, run)

    # Publish the defect changes, report and gate atomically. Model output is
    # explanatory text only. Re-read the baseline after long-running reviews.
    with service.ws.transaction(write=True) as db:
        current = _current(db, cycle)
        latest = current["runs"][-1]
        latest.update(notes=notes, error=error, finished_at=store.now(), triage_id=run["triage_id"])
        current.update(stale_reason=store.stale(db, current), _active=False)
        defects = (new_id(), "defects", "缺陷跟踪")
        _start(db, current, defects, [node[0]], "按授权核对提单、重开和关闭条件")
        _invoke(current, "defect-analysis", cycle_quality.reconcile, current, latest, latest["finished_at"])
        for issue in current["issues"]:
            entry = issue["history"][-1]
            if entry["run_id"] == latest["id"]:
                event(db, current, *defects, "issue.updated", issue["id"] + " · " + entry["text"])
        outstanding = sum(i["state"] != "closed" for i in current["issues"])
        event(db, current, *defects, "activity.completed", f"当前周期有 {outstanding} 条缺陷未关闭")
        report_node = (new_id(), "report", "测试报告与准出评估")
        _start(db, current, report_node, [defects[0], *reviewers], "按全部已授权用例汇总")
        if "_skills" in current:
            controller_plan.finished(current, notes)
        report = latest["report"] = _invoke(current, "test-report", cycle_quality.make_report, current, latest)
        summary = (f"通过 {report['passed']}/{report['total']} · 失败 {report['failed']}"
                   f" · 未验证 {report['unverified']}")
        if "_skills" in current:
            controller_loop.record(current, "生成报告", summary)
        event(db, current, *report_node, "report.created", summary, {"id": report["id"]})
        event(db, current, *report_node, "activity.completed", "已归档本轮报告")
        latest["gate_id"] = new_id()
        gate = (latest["gate_id"], "gate", "人工准出")
        _start(db, current, gate, [report_node[0]], "验证准出条件")
        text = "等待人工审阅签署" if report["eligible"] else "、".join(report["blockers"])
        event(db, current, *gate, "activity.waiting" if report["eligible"] else "activity.blocked", text)
        event(db, current, latest["id"], "controller", "nasus", "activity.completed", summary + " · " + text)
        status = store.outcome(current)
        if current["status"] == "paused" and status == "waiting_fix":
            current["_paused_from"] = status
        else:
            current["status"] = status
        store.record(current, summary + " · " + text, run_id=latest["id"])
        store.save(db, current)
