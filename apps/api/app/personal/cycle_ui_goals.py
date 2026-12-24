"""Shared execution goals, recovery budgets and the evidence needed to close a goal."""
from __future__ import annotations

from dataclasses import dataclass, field


def plan(view, trace, maximum):
    """Rebuild the next objective from the current observation and completed actions."""
    goal = view["goal"]
    state = dict(view["state"])
    available = {a for c in view["controls"] for a in c["actions"]}
    feedback = view.get("feedback", "")
    reason = ""
    if goal == "locate_title":
        objective, reason = "validate_title", "在当前会话中重新核对标题来源，不再发送问题。"
    elif goal == "verify_identity":
        objective, reason = "bind_identity", "首问已提交，仅复查标识，不允许再次发送。"
    elif goal == "verify_new":
        objective = "confirm_transition"
        if "confirm_fresh" in view["choices"]:
            objective = "evaluate_reset"
            reason = "已找到独立切换线索，主控核实首问条件，收到回复后再核验真实标题。"
        elif "proceed" in view["choices"]:
            if state.get("identity") == "stale":
                reason = "旧标识仍显示，主区域已重置。首问后必须核实不同的新标识。"
            elif state.get("identity") == "fresh":
                reason = "发现新的稳定会话标识，核对该会话的使用条件。"
            elif state.get("after", {}).get("title") == "missing":
                reason = "新会话尚无标题元素，首问后须核验新标识和实际生成的标题。"
            else:
                reason = "已取得独立会话切换证据，首问后继续核验标识。"
        else:
            objective = "resolve_" + state.get("obstacle", "pending")
            reason = "新建仅执行一次，正在重新观察会话切换结果。"
    elif goal == "uncover" or state.get("dialog"):
        objective, reason = "remove_obstruction", "仅处理可安全关闭的引导，然后回到原目标。"
    elif state.get("loading"):
        objective, reason = "wait_for_page", "等待当前页面更新。"
    elif goal in available or set(view["choices"]).intersection({"ready", "enter", "inspect"}):
        objective = "select_target"
    elif available.intersection({"expand", "hover"}):
        objective, reason = "explore_menu", "当前目标未显示，探索未尝试的菜单入口。"
    else:
        objective, reason = "locate_target", "未定位到唯一可用的目标，等待或重新观察。"
    if feedback == "surveyed":
        reason = "已补查可访问性角色和主区域结构，依据新观察复核当前目标。"
    elif feedback == "image_rejected_use_local":
        reason = "图像请求被明确拒绝，改用本机比对结果重新判断。"
    elif feedback in {"page_changed", "fresh_state_changed", "invalid_choice"}:
        reason = "上次选择已失效，保留已完成操作，依据当前页面重新选择。"
    state["plan"] = dict(objective=objective, calls_left=maximum-len(trace),
                         last_outcome=trace[-1]["outcome"] if trace else "start")
    return dict(view, state=state), reason


@dataclass
class Recovery:
    """A finite read-only action set after a single irreversible operation."""
    attempts: dict = field(default_factory=dict)
    feedback: str = "new_clicked_once"

    def choices(self, ready, visual, *, assess=False, survey=False):
        result = ["stop"]
        if ready:
            result.append("confirm_fresh" if assess else "proceed")
        if survey and not self.attempts.get("survey"):
            result.append("survey")
        for name, limit in (("recheck", 2), ("wait", 2), ("visual", int(visual))):
            if self.attempts.get(name, 0) < limit:
                result.append(name)
        return result

    def record(self, action, feedback):
        self.feedback = feedback
        self.attempts[action] = self.attempts.get(action, 0) + 1
        return self.attempts[action]


def independent(proof):
    """The same independence boundary applies before submission and at review.

    Only a real change observed after the authorized click can establish a
    deferred first turn. A visual delta alone cannot do so.
    """
    if "fresh_id" in proof:
        return "stale_id" not in proof
    if "stale_id" in proof:
        return ({"title_reset"} <= proof and bool(proof & {"messages_cleared", "visual_changed"})
                or {"messages_cleared", "composer_reset", "new_invitation"} <= proof)
    if proof.intersection({"welcome", "ready", "composer_reset", "new_invitation"}):
        return True
    return ({"messages_cleared", "surface_changed"} <= proof or
            "title_absent" not in proof and
            len(proof.intersection({"title_reset", "messages_cleared", "visual_changed"})) >= 2)


def complete(proof, provisional):
    if proof.intersection({"unchanged", "loading", "blocked", "pending_id"}):
        return False
    if not {"stable", "empty_surface"} <= proof:
        return False
    if "fresh_id" in proof:
        return not provisional and "stale_id" not in proof and bool(proof & {"prebound_id", "bound_id"})
    if not {"bound_id", "empty_editor"} <= proof:
        return False
    return independent(proof)
