"""Local diagnostics for a stopped design. Never issue a test report or a sign-off ID."""
from __future__ import annotations

from . import delegate_environment
from .cycle_quality import _md, _row

_STAGES = {"analysis": "需求评估", "planning": "测试设计", "generation": "用例生成",
           "review": "用例复核", "admission": "执行计划核验"}


def stopped(cycle):
    if not cycle.get("_work", {}).get("design_stop") or not cycle.get("delegation"):
        return False
    d, run = cycle["delegation"], cycle["runs"][-1]
    scenes = d.get("scenarios")
    return (cycle["status"] == "blocked" and d["stage"] in _STAGES
            and not d.get("response_unknown") and not d["questions"]
            and not run["results"] and not run["report"] and not cycle["cases"]
            and bool(scenes)
            and all(s["status"] in {"blocked", "dependent"} for s in scenes))


def restore(cycle):
    """Hydrate P18 stops in memory, preserving the snapshot if the user then retries."""
    if "_preparation_report" not in cycle and stopped(cycle):
        cycle["_preparation_report"] = build(cycle, cycle["updated_at"])


def _guidance(cycle, scenes):
    from . import delegate_grant

    codes = {s["code"] for s in scenes}
    if delegate_grant.available(cycle):
        if not cycle["allow_writes"] and ("write_denied" in codes or any(
                s.get("access") == "write" and "未授权" in s["reason"] for s in scenes)):
            return "本轮为只读。若测试环境允许提交数据，可在原周期核对并补充写入授权。"
        if cycle["allow_writes"] and any(s["code"] == "shared_target" and s["status"] == "blocked"
                                         and ("会话" in s["rule"] or "发送" in s["rule"]) for s in scenes):
            return "已允许写入。若对话可分别验证，可在原周期补充独立会话准备授权，再核对共享状态。"
    if codes & {"unverified_setup", "rule_prerequisite", "ambiguous_session", "dependency_unknown",
                "dependency_cycle", "shared_target", "write_dependency"}:
        return "先核对直接受限场景的初始状态、共享数据和依赖顺序。请先验证前置场景，再检查受影响的场景。"
    if codes & {"incomplete_source", "expected_evidence", "invalid_evidence", "incomplete_coverage",
                "unverified_source", "assertion_mismatch", "action_mismatch"}:
        return "先对照验收原文，核对触发操作、输入和预期结果是否对应。若需修改需求，请保存修订并新建周期。"
    return "先处理直接受限的原因，再复核受影响的场景。"


def build(cycle, at):
    """Freeze one concise snapshot without the model payload, test inputs, or browser state."""
    d, run = cycle["delegation"], cycle["runs"][-1]
    scenes = d["scenarios"]
    groups = delegate_environment.impacts(scenes)
    # An AC can depend on more than one root. Never sum per-group descendant counts.
    direct = sum(s["status"] == "blocked" for s in scenes)
    dependent = len(scenes) - direct
    next_step = _guidance(cycle, scenes)
    lines = [
        "# 测试准备诊断报告", "",
        f"**本轮未执行用例，不能准出。** 共 {len(scenes)} 项受限，直接受限 {direct} 项，连带影响 {dependent} 项。",
        "", f"- 测试周期 {_md(cycle['id'])} · 运行 {_md(run['id'])}",
        f"- 需求 {_md(d['design_id'])} · v{d['design_revision']} · {_STAGES[d['stage']]} · {_md(at)}",
        f"- {'入口和额外服务' if cycle.get('browser_origins') else '同源'}写入{'已授权' if cycle['allow_writes'] else '未授权'} · "
        f"独立会话准备{'已授权' if cycle.get('prepare_sessions') else '未授权'}",
        "", "## 后续处理", "", next_step,
        "", ("当前依据下可用的修复方案已用尽，已保留验收条件和诊断记录，不会重复请求模型。"
             if d.get("recovery_exhausted") else
             "继续时沿用原授权和已复核的验收条件，仅处理未完成的工作。模型调用可能计费。"),
        "", "## 受限根因及影响范围", "",
        "| 原因 | 直接影响 | 连带影响 | 建议 |", "| --- | --- | --- | --- |",
    ]
    for group in groups:
        lines.append(_row(group["reason"], "、".join(group["roots"]),
                          "、".join(group["affected"]) or "无", group["suggestion"] or "核对对应场景的策略节点"))
    lines += ["", "## 场景明细", "", "| 编号 | 受限类型 | 诊断代码 | 前置场景 | 策略尝试次数 |",
              "| --- | --- | --- | --- | --- |"]
    attempts = {s["id"]: s.get("attempts") for s in d.get("strategies", [])}
    for s in scenes:
        lines.append(_row(s["id"], "直接" if s["status"] == "blocked" else "连带", s["code"],
                          "、".join(s["depends_on"]) or "无", attempts.get(s["id"]) or "—"))
    return dict(at=at, stage=d["stage"], run_id=run["id"], direct=direct, dependent=dependent,
                next_step=next_step, markdown="\n".join(lines) + "\n")
