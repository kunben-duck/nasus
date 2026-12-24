"""Select the next authorized operation from durable evidence, never from a model-supplied plan."""
from __future__ import annotations

from dataclasses import dataclass
import re

from . import controller_plan, delegate_assertions, delegate_model
from .agent_generation import InvalidResult, ReviewObjection, UnsafeProposal
from .storage import Conflict


@dataclass(frozen=True)
class Decision:
    operation: str
    action: str
    reason: str
    target: str = ""


def record(cycle, action, reason, target=""):
    """Only host labels, counters and references are exposed on the progress panel."""
    actions = cycle["delegation"].setdefault("agent_actions", [])
    number = actions[-1]["step"] + 1 if actions else 1
    actions.append(dict(step=number, action=action, target=target[:160], reason=reason))
    del actions[:-160]


def advanced(previous, d, work):
    """A new log entry or activity ID alone cannot justify another call.

    Concurrent planning waves persist their own intermediate snapshots and
    have independent per-job retry budgets.
    """
    before = previous["delegation"]
    if (work.get("planning_jobs") or work.get("design_stop") or d.get("questions")
            or d["stage"] != before["stage"]):
        return True
    if any(d.get(key) != before.get(key) for key in ("criteria", "acceptance", "scenarios", "strategies")):
        return True
    ignored = {"in_flight", "requires", "context"}
    old = previous["_work"]
    return any(old.get(k) != work.get(k) for k in (old.keys() | work.keys()) - ignored)


def _strategy(cycle, job):
    remaining = job["remaining"]
    if not remaining:
        return Decision("strategy", "隔离受限场景", "检查其余场景能否独立执行")
    first = remaining[0]["id"]
    if (job.get("route") == "derive" and not job.get("inspected") and first in job.get("corrections", {})
            and cycle.get("browser_authorized") and "ui-automation" in cycle.get("_skills", {}) and ui_rules(job)):
        return Decision("observe", "补充只读探索", "直接推导未通过，先核对页面线索再修正本项", first)
    if first in job.get("corrections", {}) or first in job.get("field_retries", {}):
        return Decision("strategy", "局部修正", "保留其他场景，按校验反馈修正本项", first)
    target = "、".join(i["id"] for i in remaining[:1 if job.get("single") else 5])
    if ("observations" not in job and cycle.get("browser_authorized")
            and "ui-automation" in cycle.get("_skills", {}) and ui_rules(job)):
        if cycle.get("model_planning") and not job.get("route"):
            return Decision("choose", "选择设计方案", "结合已有依据决定是否需要只读探索或逐项推导", target)
        return Decision("observe", "只读探索", "仅核对授权入口中与需求相关的控件", target)
    return Decision("strategy", "推导执行策略", "只补全未覆盖的操作和预期", target)


def ui_rules(job):
    return [item["rule"] for item in job["remaining"]
            if not re.search(r"\b(?:GET|POST|PUT|PATCH|DELETE)\s+/", item["rule"], re.I)]


def decide(cycle):
    """Compute the next action afresh after each observation, including after a restart."""
    d, w = cycle["delegation"], cycle["_work"]
    stage = d["stage"]
    if w.get("design_stop"):
        return Decision("recover", "核对恢复方案", "保留原授权、业务决策和有效设计，检查受限项的证据")
    if review := w.get("clarify"):
        return Decision("clarify", "复核疑问", "优先检查原文和已保存的业务决策",
                        "、".join(i["id"] for i in review["remaining"][:5]))
    if stage == "analysis":
        if w.get("semantic"):
            return Decision("skill", "复核验收条件", "仅复核尚未确认的原文依据")
        if delta := w.get("incremental"):
            return Decision("skill", "增量分析", "仅核对新增回答影响的条件", "、".join(delta["affected"]))
        return Decision("skill", "需求分析", "提取本次需求的验收条件及证据")
    if stage == "planning":
        if job := w.get("strategy"):
            return _strategy(cycle, job)
        if w.get("independent"):
            return Decision("skill", "沿用已核验设计", "核对操作与依赖，跳过重复的规划和生成")
        if w.get("planning_jobs"):
            return Decision("skill", "继续分批设计", "保留已完成批次，合并本轮可用结果")
        # Prefer exact, independently bound outcomes for multi-source requirements.
        # A single unbound or disputed action keeps the ordinary planning route.
        if (not d.get("deferred_criteria") and not d.get("questions") and not w.get("feedback")
                and not w.get("no_plan_fallback") and not w.get("field_retry")
                and any(len({s["source"] for s in c["evidence"]}) > 1 and c.get("assertions")
                        for c in d.get("acceptance", []))
                and (drafts := delegate_assertions.drafts(cycle))):
            w["independent"] = drafts
            return Decision("skill", "按断言组装用例", "已定位全部操作和预期，直接核对依赖与覆盖")
        return Decision("skill", "测试规划", "按已确认的验收条件拆解，并核对可复用的用例")
    if stage == "generation":
        if repair := w.get("repair"):
            return Decision("skill", "局部重新生成", "仅替换复核未通过的用例", f"{len(repair)} 个测试点")
        return Decision("skill", "用例生成", "仅处理未完成的测试点", f"已处理 {w['cursor']} 个")
    if stage == "review":
        return Decision("skill", "覆盖复核", "逐项核对原文、操作、断言和复核意见", f"{len(w['rows'])} 条用例")
    if stage == "admission":
        if len(w["plans"]) == len(w["rows"]):
            return Decision("publish", "锁定执行范围", "全部候选用例已复核，重新校验授权和版本")
        return Decision("skill", "执行计划核验", "核对操作、依赖和权限", f"第 {len(w['plans']) + 1} 条")
    raise Conflict("无法确定当前任务的下一步，已停止执行。")


def choose(node, cycle):
    """One optional model decision per strategy queue, isolated from strategy generation."""
    job = cycle["_work"]["strategy"]
    controller_plan.require(cycle, "case-generation")
    choices = ["inspect", "derive"]
    if len(job["remaining"]) > 1:
        choices.append("individual")
    # No credentials, browser observations, addresses or execution command channel.
    candidates = [dict(id=i["id"], statement=i["statement"][:320]) for i in job["remaining"][:5]]
    try:
        route = node.call(delegate_model.route, candidates, choices, controller=True)
    except (UnsafeProposal, ReviewObjection) as exc:
        from . import provider
        raise provider.ModelError(str(exc), unknown=exc.unknown) from None
    except InvalidResult as exc:
        if exc.unknown:
            raise
        route = None
    job["route"] = route if route in choices else "inspect"
    reason = "主控建议先观察已授权入口" if route in choices else "没有可用的主控建议，使用本机只读探索"
    if job["route"] == "derive":
        job["observations"] = []
        reason = "主控选择直接依据原文设计，跳过可选页面探测"
    elif job["route"] == "individual":
        job["single"] = True
        reason = "主控选择先观察入口，再逐项设计以隔离异常"
    controller_plan.change(cycle, reason)
    record(cycle, "确定设计方案", reason)
    cycle["_work"]["requires"] = [node.done(reason)]
