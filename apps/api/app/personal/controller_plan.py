"""The controller owns a versioned plan per run. Only frozen cases can become actions."""
from __future__ import annotations

from . import cycle_schedule, delegate_runtime, skill_registry
from .storage import Conflict

_STAGES = (
    ("analysis", "requirement-analysis"),
    ("planning", "test-planning"),
    ("generation", "case-generation"),
    ("review", "coverage-check"),
    ("admission", "plan-validation"),
)
_ACTIONS = {"ui-automation", "api-testing"}
_FINAL = {"done", "skipped", "failed", "unverified"}


def _grants(cycle):
    if not cycle.get("authorized"):
        return set()
    grants = {"project", "http"}
    if cycle["browser_authorized"]:
        grants.add("browser")
    if cycle["delegation"]["include_code"]:
        grants.add("code")
    if cycle["parallel_review"]:
        grants.add("review")
    return grants


def require(cycle, skill):
    return skill_registry.require(cycle["_skills"], skill, grants=_grants(cycle))


def invoke(cycle, skill_id, *args, **kwargs):
    return skill_registry.invoke(cycle["_skills"], skill_id, *args, grants=_grants(cycle), **kwargs)


def plan(cycle):
    return cycle["runs"][-1]["plan"]


def change(cycle, reason):
    data = plan(cycle)
    data["revision"] += 1
    data["changes"].append(dict(revision=data["revision"], reason=reason))


def _add(cycle, identifier, skill_id, deps, title="", *, after=None, **fields):
    skill = require(cycle, skill_id)
    task = dict(id=identifier, title=title or skill.name, skill=skill.id, skill_name=skill.name,
                version=skill.version, status="pending", depends_on=list(deps), reason="", **fields)
    tasks = plan(cycle)["tasks"]
    if after:
        tasks.insert(tasks.index(after) + 1, task)
    else:
        tasks.append(task)
    return task


def _tasks(cycle):
    return {t["id"]: t for t in plan(cycle)["tasks"]}


def initialize(cycle):
    run = cycle["runs"][-1]
    goal = cycle["delegation"]["requirement"]
    run["plan"] = dict(goal=goal if len(goal) <= 500 else goal[:499] + "…",
                       revision=0, tasks=[], changes=[], source="local",
                       strategy="按验收条件拆分测试点，先复核覆盖和授权，再执行")
    if cycle["cases"]:
        bind(cycle)
        return
    if cycle["parallel_review"]:
        require(cycle, "parallel-review")
    if not _ACTIONS.intersection(cycle["_skills"]):
        raise Conflict("请在项目技能中至少启用浏览器自动化或接口测试。")
    reset(cycle, "根据需求和本轮授权选择技能，开始评估可测范围")


def reset(cycle, reason):
    data = plan(cycle)
    data["tasks"] = []
    deps = []
    previous = cycle["delegation"]["stage"] != "analysis"
    for stage, skill_id in _STAGES:
        if stage == cycle["delegation"]["stage"]:
            previous = False
        _add(cycle, stage, skill_id, deps)
        deps = [stage]
        if stage == "analysis":
            for skill in ("history-search", "code-analysis"):
                if (skill == "history-search" and skill in cycle["_skills"]
                        or skill == "code-analysis" and cycle["delegation"]["include_code"]):
                    _add(cycle, skill, skill, [])
                    deps.append(skill)
        if previous:
            for key in deps:
                _tasks(cycle)[key]["status"] = "done"
    change(cycle, reason)


def begin_step(cycle):
    stage = cycle["delegation"]["stage"]
    tasks = _tasks(cycle)
    task = tasks[stage]
    if (dict(_STAGES)[stage] != task["skill"]
            or any(tasks[d]["status"] not in {"done", "skipped"} for d in task["depends_on"])):
        raise Conflict("主控计划的前置任务尚未完成。")
    task.update(status="running", reason="")
    if stage == "analysis":
        for name in ("history-search", "code-analysis"):
            if name in tasks:
                tasks[name]["status"] = "running"
    return task["skill"]


def complete_step(cycle, stage):
    d, work, tasks = cycle["delegation"], cycle["_work"], _tasks(cycle)
    task = tasks[stage]
    if stage == "analysis":
        for name in ("history-search", "code-analysis"):
            if name in tasks:
                tasks[name]["status"] = "done"
        task["reason"] = f"提取 {len(d['criteria'])} 项验收条件"
    if d["questions"]:
        return
    if stage == "planning":
        if work.get("planning_jobs") and d["stage"] == stage:
            batches = d["planning_batches"]
            finished = sum(item["status"] in {"completed", "fallback"} for item in batches)
            task.update(reason=f"已处理 {finished}/{len(batches)} 批测试设计", status="pending")
            return
        if d["stage"] == "review":
            tasks["generation"].update(status="skipped", reason="已具备可复核用例，无需调用生成模型")
        task["reason"] = f"拆分为 {len(d['points'])} 个测试点，复用 {d['reused']} 条用例"
        change(cycle, task["reason"])
    elif stage == "generation":
        task["reason"] = f"已生成 {d['generated']} 条用例"
    elif stage == "review" and d["stage"] == "generation":
        reason = f"覆盖复核发现缺口，仅重新生成 {len(work['repair'])} 个测试点，保留其余结果"
        fix = _add(cycle, "repair", "case-repair", ["planning"], "定位待修正用例", after=tasks["planning"])
        fix.update(status="done", reason=reason)
        tasks["generation"].update(status="pending", reason=reason, depends_on=["repair"])
        task.update(status="pending", reason="待修正后重新核对全部覆盖")
        change(cycle, reason)
        return
    elif stage == "admission":
        task["reason"] = f"已核验 {len(work['plans'])}/{len(work['rows'])} 条用例"
    task["status"] = "done" if stage != d["stage"] else "pending"
    if stage == "admission" and len(work["plans"]) == len(work["rows"]):
        task["status"] = "done"


def blocked(cycle, reason):
    if "_skills" not in cycle:
        return
    for task in plan(cycle)["tasks"]:
        if task["status"] == "running":
            task.update(status="blocked", reason=reason)
    change(cycle, reason)


def action(case):
    return "ui-automation" if case["auto_ui"] else "api-testing"


def serial(cycle):
    return cycle.get("login_required") or cycle["allow_writes"]


def bind(cycle):
    """Schedule waves by completion. Business prerequisites additionally require evidence."""
    run, data = cycle["runs"][-1], plan(cycle)
    cases = cycle["cases"]
    schedule = cycle.get("_work", {}).get("schedule")
    deps = ["admission"] if data["tasks"] else []
    if serial(cycle):
        strategy, width = "保持授权顺序，逐条执行登录或允许写入的任务", 1
    elif schedule:
        cases = [cases[i - 1] for i in schedule["order"]]
        width = schedule["parallelism"]
        order = " → ".join(map(str, schedule["order"]))
        strategy = f"主控模型按原用例序号排定优先级 {order}，首条完成后每批最多 {width} 条"
        data["source"] = "model"
    else:
        cases = sorted(cases, key=lambda c: c["case_id"] not in run["priority"])
        width = 3
        strategy = "优先复测未解决项，再验证其余用例" if run["priority"] else "先验证首条，只读用例通过后分批并行"
    if len(cases) == 1:
        strategy = "按原顺序执行全部步骤，逐项核对证据"
    parents = delegate_runtime.prerequisites(cycle)
    instances = cycle_schedule.enabled(cycle)
    if parents:
        # An advisory model order cannot put a dependent before its prerequisite.
        # Login limits concurrency, not business order. Preserve the approved
        # order only when something in the scope can actually mutate state.
        read_only = not cycle["allow_writes"] or all(
            not c["auto_ui"] and all(s["method"] == "GET" for s in c["steps"]) for c in cases)
        if read_only or instances:
            cases = delegate_runtime.order(cases, parents)
        strategy = "按场景前置关系核对本轮证据，依赖未通过时仅隔离相关场景"
    if instances:
        strategy = ("登录窗口按业务前置顺序逐项切换测试会话" if cycle.get("login_required") else
                    "按业务实例调度，独立测试会话最多 3 项并行，同一会话和前置操作按顺序执行")
    data["strategy"] = strategy
    wave, keys = [], {}
    for i, case in enumerate(cases):
        predecessors = [keys[cid] for cid in parents.get(case["case_id"], {}) if cid in keys]
        if not instances and (i == 1 or len(wave) == width or any(p in wave for p in predecessors)):
            deps, wave = wave, []
        key = f"case-{i + 1}"
        keys[case["case_id"]] = key
        required = list(dict.fromkeys([*deps, *predecessors]))
        task = _add(cycle, key, action(case), required, case["number"] + " · " + case["content"]["title"],
                    case_id=case["case_id"])
        task["reason"] = f"核对 {len(case['steps'])} 个步骤" if case["steps"] else "执行前解析步骤"
        if instances and (env := case.get("environment")):
            task["reason"] += f" · 测试会话 {env['instance']}"
        wave.append(key)
    deps = list(wave)
    if cycle["parallel_review"]:
        _add(cycle, "review-results", "parallel-review", deps)
        deps = ["review-results"]
    _add(cycle, "defects", "defect-analysis", deps)
    _add(cycle, "report", "test-report", ["defects"])
    change(cycle, f"锁定 {len(cases)} 条授权用例。{strategy}")


def check_execution(cycle):
    # Deployment may have changed while paused. Check the complete chain
    # before a request can be sent, including the handlers that record its result.
    for name in ("evidence-review", "defect-analysis", "test-report"):
        require(cycle, name)
    if cycle["parallel_review"]:
        require(cycle, "parallel-review")
    for name in sorted({action(case) for case in cycle["cases"]}):
        require(cycle, name)


def next_batch(cycle):
    run, tasks = cycle["runs"][-1], _tasks(cycle)
    check_execution(cycle)
    cases = {case["case_id"]: case for case in cycle["cases"]}
    done = {r["case_id"] for r in run["results"]}
    batch = []
    for task in tasks.values():
        if task["skill"] not in _ACTIONS or task["case_id"] in done:
            continue
        case = cases.get(task["case_id"])
        if not case or task["skill"] != action(case) or task["status"] not in {"pending", "running"}:
            raise Conflict("计划任务与本轮授权用例不一致。")
        if all(tasks[d]["status"] in _FINAL for d in task["depends_on"]):
            batch.append(case)
    return cycle_schedule.batch(cycle, batch) if cycle_schedule.enabled(cycle) else batch


def begin_batch(cycle, batch):
    ids = {case["case_id"] for case in batch}
    for task in plan(cycle)["tasks"]:
        if task["skill"] in _ACTIONS and task["case_id"] in ids:
            task["status"] = "running"


def observe(cycle, result):
    data = plan(cycle)
    tasks = [t for t in data["tasks"] if t["skill"] in _ACTIONS]
    task = next(t for t in tasks if t["case_id"] == result["case_id"])
    case = next(c for c in cycle["cases"] if c["case_id"] == task["case_id"])
    status, _ = invoke(cycle, "evidence-review", case, result)
    task.update(status="done" if status == "passed" else status, reason=f"已取得 {len(result['steps'])} 步证据")
    if status == "passed":
        return
    # Never cancel a peer already running, or retry an action with an uncertain outcome.
    label = "断言失败" if status == "failed" else "证据不足"
    review = _add(cycle, "check-" + task["id"], "evidence-review", [task["id"]],
                  case["number"] + " · 异常证据复核", after=task)
    review.update(status="done", reason=label + "，保留原始证据，不重复操作")
    if cycle.get("delegation", {}).get("scenarios"):
        task["reason"] = result["summary"][:240]
        change(cycle, f"{case['number']} {label}，保留独立场景，逐项核对后续依赖，不自动重放")
        return
    pending = [t for t in tasks if t["status"] == "pending"]
    deps = [t["id"] for t in tasks if t["status"] == "running"] + [review["id"]]
    for future in pending:
        future.update(depends_on=deps, reason="单独执行，隔离异常影响")
        deps = [future["id"]]
    tail = _tasks(cycle)
    tail.get("review-results", tail["defects"])["depends_on"] = deps
    reason = f"{case['number']} {label}，已复核证据"
    if pending:
        data["strategy"] = "隔离异常，剩余用例逐条执行"
        reason += f"，剩余 {len(pending)} 条改为逐条执行"
    change(cycle, reason + "，不自动重放")


def finishing(cycle, error):
    tasks = _tasks(cycle)
    for task in tasks.values():
        if task["skill"] in _ACTIONS and task["status"] not in _FINAL:
            task.update(status="unverified", reason=error or "缺少执行证据")
    if "review-results" in tasks:
        tasks["review-results"]["status"] = "running"
    tasks["defects"]["status"] = "running"


def finished(cycle, notes):
    tasks = _tasks(cycle)
    if "review-results" in tasks:
        tasks["review-results"].update(status="done" if notes else "skipped",
                                       reason="" if notes else "未取得辅助意见")
    tasks["defects"]["status"] = tasks["report"]["status"] = "done"
