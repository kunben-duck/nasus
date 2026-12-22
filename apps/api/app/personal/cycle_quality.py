"""Local assertion triage, issue lifecycle and immutable per-build release evidence."""
from __future__ import annotations

import html
import re
from collections import Counter

from . import cycle_ui
from .storage import Conflict

_STATES = {"pending": "待确认提单", "open": "待处理", "working": "处理中", "fixed": "待验证",
           "reopened": "已重开", "closed": "已验证关闭"}
_STATUS = {"passed": "通过", "failed": "失败", "unverified": "未验证"}
_RUNS = {"initial": "初测", "regression": "回归", "retry": "重试", "supplement": "补测"}
_ACTIVE = {"open", "working", "reopened"}
_TRACE_INVALID = "验收条件、原文证据或用例关联未通过核对，不能准出"
_VERIFIED = {"exact": "原文一致", "normalized": "排版规范化后匹配", "semantic": "语义复核通过"}
_STAGES = {"analysis": "需求分析", "semantic": "语义复核", "planning": "测试设计",
           "generation": "用例生成", "review": "质量复核", "admission": "执行计划核验"}


def _result(case, result):
    """Validate a complete pass or a contiguous prefix ending in an assertion failure."""
    if not result:
        return "unverified", "未收到执行结果"
    steps, evidence = case["steps"], result["steps"]
    status = result["status"]
    if status == "unverified":
        return status, result["summary"] or "未取得有效证据"
    if not evidence or len(evidence) > len(steps) or status not in _STATUS:
        return "unverified", "缺少有效步骤证据"
    for i, (plan, actual) in enumerate(zip(steps, evidence), 1):
        if plan["method"] == "UI":
            # A click, timeout or navigation error alone never proves a product defect.
            matches = (actual.get("action") == plan["action"] and actual["path"] == cycle_ui.logical_path(plan)
                       and (not case.get("auto_ui") or actual.get("source_step") == plan["source_step"])
                       and (actual["status"] != "failed" or plan["action"].startswith("expect_")))
        else:
            matches = plan["path"].split("?", 1)[0] == actual["path"].split("?", 1)[0]
        if (actual["index"] != i or plan["method"] != actual["method"] or not matches
                or actual["status"] != (status if i == len(evidence) else "passed")):
            return "unverified", "步骤证据与授权计划或结论不一致"
    if status == "passed" and len(steps) != len(evidence):
        return "unverified", "未执行全部授权步骤"
    if status == "passed" and cycle_ui.browser_case(case) and not steps[-1]["action"].startswith("expect_"):
        return "unverified", "浏览器操作缺少最终断言"
    return status, result["summary"]


def _explored(case, row):
    """Each reviewed action needs a corresponding decision, independent of navigation clicks."""
    # Older P6 evidence has no checkpoints. Only plans compiled as workflows
    # require a reviewer checkpoint between a completed stage and the next action.
    workflow = case.get("plan_source") == "workflow"
    required = {"match", "verify", "checkpoint"} if workflow else {"match", "verify"}
    observed = [(entry.get("step"), entry.get("phase")) for entry in row.get("exploration", [])
                if entry.get("phase") in required]
    expected = []
    for step in row["steps"]:
        action = step["action"]
        if step.get("actual_action", action) != action and not (
                case.get("plan_source") in ("goal", "workflow")
                and action == "fill" and step["actual_action"] == "select"):
            return False
        if action != "open":
            index = step["index"]
            assertion = action.startswith("expect_")
            expected.append((index, "verify" if assertion else "match"))
            if (workflow and assertion and step["status"] == "passed" and
                    (index == len(case["steps"]) or case["steps"][index]["source_step"] != step["source_step"])):
                expected.append((index, "checkpoint"))
    return bool(expected) and observed == expected


def _valid_trace(cycle):
    """Recheck the frozen source and its links at triage and signoff, without calling a model."""
    from . import delegate_checks, delegate_evidence

    d, cases = cycle["delegation"], cycle["cases"]
    if "acceptance" not in d:
        # Legacy snapshots had neither evidence records nor per-case references.
        return not any("criterion_ids" in case for case in cases)
    try:
        items = d["acceptance"]
        if not isinstance(items, list) or not items or [item["description"] for item in items] != d["criteria"]:
            return False
        # Recompute links on temporary rows. This rechecks every character range
        # against the frozen brief and answers, without repairing the snapshot.
        rows = [{"source": case["basis"]} for case in cases]
        delegate_checks.check_plan_coverage(cycle, rows)
        for index, item in enumerate(items, 1):
            mode, spans = item["verification"], item["evidence"]
            if item["id"] != f"AC-{index:03d}" or not item["description"].strip():
                return False
            if mode == "semantic":
                if item.get("verdict") != "supported":
                    return False
            elif len(spans) != 1:
                return False
            elif mode == "exact" and item["description"] != spans[0]["text"]:
                return False
            elif mode == "normalized" and not delegate_evidence.normalized_match(item["description"], spans[0]["text"]):
                return False
        return all(row["criterion_ids"] and row["criterion_ids"] == case["criterion_ids"]
                   for row, case in zip(rows, cases, strict=True))
    except (Conflict, AttributeError, KeyError, TypeError, ValueError):
        return False


def _evaluate(cycle, run):
    # Iterate the authorized scope, not the available results. Duplicates,
    # unknown cases and missing evidence must never inflate the pass rate.
    cases = {case["case_id"]: case for case in cycle["cases"]}
    current = [case["case_id"] for case in cycle["cases"]]
    scope = run.get("case_ids", current)
    counts = Counter(scope)
    results = {}
    blockers = []
    delegation = cycle.get("delegation")
    if delegation and (delegation["stage"] != "execution" or delegation["questions"]
                       or not delegation["review"] or not delegation["criteria"]
                       or delegation["reused"] + delegation["generated"] != len(current)):
        blockers.append("全程测试尚未完成需求覆盖与用例复核")
    if delegation and not _valid_trace(cycle):
        blockers.append(_TRACE_INVALID)
    if any(cycle_ui.browser_case(c) for c in cases.values()) and not cycle.get("browser_authorized"):
        blockers.append("缺少浏览器操作授权")
    if counts != Counter(current):
        blockers.append("用例快照与本轮授权范围不一致")
    for row in run["results"]:
        cid = row["case_id"]
        if cid not in counts:
            blockers.append("收到授权范围外的用例结果")
        results[cid] = None if cid in results else row
    assessed = []
    for cid in scope:
        case = cases.get(cid)
        row = results.get(cid)
        if not case:
            case = dict(case_id=cid, number="—", content={"title": "用例快照缺失"}, point="—",
                        revision="—", design_id="—", design_revision="—", steps=[])
            status, summary, row = "unverified", "缺少授权时的用例快照", None
        elif counts[cid] > 1 or (cid in results and row is None):
            status, summary, row = "unverified", "用例或执行结果重复，无法确定唯一证据", None
        else:
            status, summary = _result(case, row)
            if case.get("auto_ui") and status != "unverified":
                try:
                    cycle_ui.check_coverage(case["steps"], case["content"], cycle["entry_path"])
                    if case.get("plan_source") == "workflow":
                        from . import cycle_workflow
                        if not cycle.get("explore"):
                            raise ValueError
                        cycle_workflow.verify_frozen({**case, "entry_path": cycle["entry_path"]},
                                                     cycle.get("allow_writes"))
                except (ValueError, KeyError, TypeError):
                    status, summary = "unverified", "操作和断言未完整覆盖已确认用例"
                if cycle.get("explore") and not _explored(case, row):
                    status, summary = "unverified", "探索中的控件匹配或结果验证记录与用例不一致"
        assessed.append((case, row, status, summary))
    if not assessed:
        blockers.append("未纳入已确认用例")
    if not run.get("finished_at"):
        blockers.append("本轮尚未执行结束")
    if cycle["runs"] and cycle["runs"][-1]["id"] != run["id"]:
        blockers.append("已有更新的运行记录")
    if not run["build"] or run["build"] != cycle["build"]:
        blockers.append("本轮构建与当前构建不一致")
    if cycle.get("stale_reason") or cycle.get("status") == "stale":
        blockers.append("测试依据已变更，需重新确认范围")
    if run.get("error"):
        blockers.append("本轮执行异常，不能用于准出")
    return assessed, list(dict.fromkeys(blockers))


def _record(issue, run, at, kind, text):
    issue["history"].append(dict(at=at, run_id=run["id"], build=run["build"], kind=kind, text=text))


def reconcile(cycle, run, at: str):
    """Apply valid observations once. An issue belongs to a case step, not a build."""
    rows, blockers = _evaluate(cycle, run)
    if blockers:
        return
    issues = cycle["issues"]
    index = {(issue["case_id"], issue["step"]): issue for issue in issues}
    for case, row, status, summary in rows:
        cid = case["case_id"]
        steps = row["steps"] if row and status != "unverified" else []
        for step in range(1, len(case["steps"]) + 1):
            evidence = steps[step - 1] if step <= len(steps) else None
            issue = index.get((cid, step))
            if issue and any(item["run_id"] == run["id"] for item in issue["history"]):
                continue
            if evidence and evidence["status"] == "failed":
                if not issue:
                    issue = dict(id=f"BUG-{cycle['id'][:8]}-{len(issues) + 1:03d}", case_id=cid, step=step,
                                 title=f"{case['number']} · {case['content']['title']} · 第 {step} 步",
                                 state="open" if cycle["auto_bug"] else "pending", owner="", history=[])
                    issues.append(issue)
                    index[cid, step] = issue
                elif issue["state"] in ("closed", "fixed"):
                    issue["state"] = "reopened"
                _record(issue, run, at, "failure", f"{_STATES[issue['state']]}。预期 {evidence['expected']}，"
                        f"实际 {evidence['actual']}。{summary}")
            elif issue and issue["state"] != "closed":
                if not evidence:
                    _record(issue, run, at, "skipped", "原失败步骤尚未验证，保留当前状态。")
                    continue
                last = next((event["build"] for event in reversed(issue["history"])
                             if event.get("kind") == "failure"), issue["history"][0]["build"])
                if issue["state"] == "pending":
                    _record(issue, run, at, "pending", "原失败步骤通过，仍需人工确认提单。")
                elif run["build"] == last:
                    _record(issue, run, at, "same_build", "同一构建复测通过，仍需在新构建验证。")
                else:
                    issue["state"] = "closed"
                    _record(issue, run, at, "verified", f"新构建的原失败步骤通过，已验证关闭。实际 {evidence['actual']}")


def issue_action(cycle, command: dict, at: str):
    issue = next((item for item in cycle["issues"] if item["id"] == command.get("issue_id")), None)
    if not issue or not cycle["runs"]:
        raise Conflict("当前测试周期中没有这条缺陷。")
    action = command.get("action")
    allowed = {"file": {"pending"}, "assign": _ACTIVE, "fixed": _ACTIVE}
    if issue["state"] not in allowed.get(action, ()):
        raise Conflict("缺陷状态已变化或操作不允许。关闭需要新构建的回归证据。")
    owner = (command.get("owner") or "").strip()
    note = (command.get("note") or "").strip()
    if action == "assign" and not owner:
        raise Conflict("请填写缺陷负责人。")
    if owner:
        issue["owner"] = owner
    issue["state"] = "fixed" if action == "fixed" else ("working" if issue["owner"] else "open")
    text = {"file": "已确认本地提单", "assign": "已分配", "fixed": "已标记修复，等待回归验证"}[action]
    if issue["owner"]:
        text += " · 负责人 " + issue["owner"]
    _record(issue, cycle["runs"][-1], at, action, text + (" · " + note if note else ""))


def _md(value):
    """Keep submitted text on one line and out of Markdown table/link/HTML syntax."""
    text = " ".join(str(value).split())
    text = re.sub(r"[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]", "", text)
    text = html.escape(text, quote=False)
    return re.sub(r"([\\`*_|~!\[\]#])", r"\\\1", text)


def _row(*fields):
    return "| " + " | ".join(_md(field) for field in fields) + " |"


def _history(cycle, run):
    lines = ["## 构建与历史执行", "", "| 构建 | 类型 | 运行编号 | 通过 / 失败 / 未验证 | 范围 |",
             "| --- | --- | --- | --- | --- |"]
    for old in cycle["runs"]:
        if old["id"] == run["id"]:
            break
        report = old.get("report")
        counts = (f"{report['passed']} / {report['failed']} / {report['unverified']}"
                  if report else "无冻结报告")
        lines.append(_row(old["build"], _RUNS.get(old["kind"], old["kind"]), old["id"],
                          counts, report["total"] if report else "未确认"))
    if len(lines) == 4:
        lines.append(_row("无历史执行", "—", "—", "—", "—"))
    return lines


def _evidence(assessed, priority):
    lines = ["## 本轮范围和证据", "", "本轮按授权用例快照统计。未执行、未完成、证据无效的用例均计入未验证。",
             "", "| 用例 | 用例版本 | 需求与版本 | 测试点 | 结果 | 结论 |", "| --- | --- | --- | --- | --- | --- |"]
    for case, row, status, summary in assessed:
        title = f"{case['number']} · {case['content']['title']} · {case['case_id']}"
        if case["case_id"] in priority:
            title += "（优先回归）"
        lines.append(_row(title, f"v{case['revision']}", f"{case['design_id']} v{case['design_revision']}",
                          case["point"], _STATUS[status], summary))
    lines.extend(["", "### 步骤明细", "", "| 用例 | 步骤 | 操作或请求 | 预期 | 实际 | 状态 | 耗时（ms） |",
                  "| --- | --- | --- | --- | --- | --- | --- |"])
    for case, row, status, _ in assessed:
        ref = f"{case['number']} · {case['case_id']}"
        steps = row["steps"] if row else []
        for i, plan in enumerate(case["steps"], 1):
            step = steps[i - 1] if i <= len(steps) and steps[i - 1]["index"] == i else None
            if plan["method"] == "UI":
                operation = cycle_ui.LABELS[plan["action"]]
                request = f"浏览器 · {operation} {cycle_ui.logical_path(plan)}"
                if plan.get("source_step"):
                    request = f"原步骤 {plan['source_step']} · {request}"
                fallback = operation
            else:
                request = f"{plan['method']} {plan['path'].split('?', 1)[0]}"
                fallback = f"HTTP {plan['status']}"
            if step and (status != "unverified" or row["status"] == "unverified"):
                lines.append(_row(ref, i, request, step["expected"], step["actual"],
                                  _STATUS.get(step["status"], "未验证"), step["duration_ms"]))
            else:
                lines.append(_row(ref, i, request, fallback, "无有效证据", "未验证", "—"))
    return lines


def _routes(assessed):
    if not any(case.get("auto_ui") for case, *_ in assessed):
        return []
    lines = ["", "## 浏览器探索路径", "", "导航尝试单独记录，只有原用例中的断言参与结果判定。", "",
             "| 用例 | 尝试的入口 | 最终入口路径 | 已匹配控件 | 调整次数 |", "| --- | --- | --- | --- | --- |"]
    for case, row, _, _ in assessed:
        if not case.get("auto_ui"):
            continue
        entries = (row or {}).get("exploration", [])
        choices = [e["label"] for e in entries if e["phase"] == "navigate"]
        matches = [e["label"] for e in entries if e["phase"] == "match"]
        path = (row or {}).get("route", [])
        lines.append(_row(case["number"], " → ".join(choices) or "—",
                          " → ".join(path) or ("直接定位" if matches else "—"), " → ".join(matches) or "—",
                          sum(e["phase"] in ("recover", "replan") for e in entries)))
    phases = {"layout": "视觉定位", "replan": "动态规划", "recover": "调整路径",
              "checkpoint": "步骤核验", "memory": "应用记忆", "stop": "停止"}
    decisions = [_row(case["number"], step["step"], phases[step["phase"]], step["text"])
                 for case, row, _, _ in assessed for step in (row or {}).get("exploration", [])
                 if step["phase"] in phases]
    if decisions:
        lines.extend(["", "### 浏览器决策与步骤核验", "", "| 用例 | 步骤 | 节点 | 依据与处理 |",
                      "| --- | --- | --- | --- |", *decisions])
    return lines


def _acceptance_trace(cycle):
    items = cycle["delegation"].get("acceptance")
    if not items:
        return []
    lines = ["", "### 验收条件与原文证据", "", "| 编号 | 验收条件 | 核验方式 | 关联用例 |",
             "| --- | --- | --- | --- |"]
    for item in items:
        numbers = [case["number"] for case in cycle["cases"] if item["id"] in case["criterion_ids"]]
        mode = _VERIFIED[item["verification"]]
        if item["verification"] == "semantic" and item.get("reason"):
            mode += " · " + item["reason"]
        lines.append(_row(item["id"], item["description"], mode, "、".join(numbers)))
    lines.extend(["", "原文位置按需求正文和依次追加的补充说明计算，各段用换行连接。字符从 0 起计，结束位置不计入。",
                  "", "| 编号 | 片段 | 开始 | 结束 | 原文 |", "| --- | --- | --- | --- | --- |"])
    for item in items:
        for index, span in enumerate(item["evidence"], 1):
            lines.append(_row(item["id"], index, span["start"], span["end"], span["text"]))
    return lines


def _delegated_scope(cycle, trace_valid):
    d = cycle["delegation"]
    lines = ["", "## 需求分析与用例复核", "",
             f"- 需求 {_md(d['design_id'])} · v{d['design_revision']} · 补充 {len(d['answers'])} 次",
             "- 可测性 " + _md(d["summary"]), "- 质量复核 " + _md(d["review"]),
             f"- nasus 自动纳入 {d['generated']} 条，复用已确认用例 {d['reused']} 条"]
    if d["code_summary"]:
        lines.append("- 代码影响 " + _md(d["code_summary"]))
    lines.extend("- 风险 " + _md(item) for item in d["risks"])
    if trace_valid:
        lines.extend(_acceptance_trace(cycle))
    if d.get("repairs"):
        lines.extend(["", "### 自主纠错记录", "", "| 轮次 | 发现问题 | 重新执行 | 原因 |",
                      "| --- | --- | --- | --- |"])
        for repair in d["repairs"][-2:]:
            lines.append(_row(repair["round"], _STAGES.get(repair["stage"], "测试准备"),
                              _STAGES.get(repair["target"], "测试准备"), repair["reason"]))
    lines.extend(["", "### 用例纳入依据", "", "| 用例 | 纳入方式 | 原文依据 |", "| --- | --- | --- |"])
    for case in cycle["cases"]:
        origin = "复用" if case["reused"] else "自动生成"
        if prior := case.get("based_on"):
            origin = f"基于 {prior['case_id']} v{prior['revision']} 另建"
        lines.append(_row(case["number"], origin, case.get("basis", "无原文依据")))
    return lines


def make_report(cycle, run):
    """Build a frozen assessment. Model notes and historical passes never enter the gate."""
    assessed, blockers = _evaluate(cycle, run)
    counts = Counter(status for _, _, status, _ in assessed)
    total = len(assessed)
    passed, failed, unverified = counts["passed"], counts["failed"], counts["unverified"]
    if failed:
        blockers.append(f"{failed} 条用例失败")
    if unverified:
        blockers.append(f"{unverified} 条用例未验证")
    unresolved = [issue["id"] for issue in cycle["issues"] if issue["state"] != "closed"]
    if unresolved:
        blockers.append(f"{len(unresolved)} 条缺陷未关闭")
    eligible = not blockers and passed == total and total > 0
    report_id = "RPT-" + run["id"]
    basis = "执行器核对构建标识" if cycle.get("build_path") else "人工指定构建标识"
    if cycle.get("build_source") == "unknown":
        basis = "未提供环境版本，仅按本次运行标识记录，未核验部署构建"
    rate = f"{passed / total:.1%}" if total else "—"
    lines = [
        "# " + _md(cycle["title"]) + " · 测试报告", "",
        f"- 报告编号 {_md(report_id)}",
        f"- 测试周期 {_md(cycle['id'])} · 环境 {_md(cycle['environment'])} · 构建 {_md(run['build'])}",
        f"- {_RUNS[run['kind']]} · 运行编号 {_md(run['id'])} · {_md(run['started_at'])} 至 {_md(run['finished_at'])}",
        f"- 构建依据 {basis}",
        f"- 授权范围 {total} 条 · 通过 {passed} · 失败 {failed} · 未验证 {unverified} · 通过率 {rate}",
        "", "## 准出评估", "",
        "满足客观检查条件，仍需人工签署。" if eligible else "准出受阻。",
    ]
    lines.extend("- " + _md(blocker) for blocker in blockers)
    for reason in (run.get("error"), cycle.get("stale_reason")):
        if reason:
            lines.append("- " + _md(reason))
    if run.get("reason"):
        lines.extend(["", "本轮原因 " + _md(run["reason"])])
    if cycle.get("delegation"):
        lines.extend(_delegated_scope(cycle, _TRACE_INVALID not in blockers))
    if cycle.get("explore"):
        lines.extend(_routes(assessed))
    lines.extend(["", *_evidence(assessed, run.get("priority", [])), "", "## 本地缺陷", "",
                  f"累计 {len(cycle['issues'])} 条，尚未关闭 {len(unresolved)} 条。"])
    for issue in cycle["issues"]:
        lines.extend(["", "### " + _md(issue["id"]) + " · " + _md(issue["title"]), "",
                      f"{_STATES[issue['state']]} · 负责人 {_md(issue['owner'] or '未分配')}", ""])
        for event in issue["history"]:
            lines.append("- " + " · ".join(_md(event[k]) for k in ("at", "build", "run_id", "text")))
    lines.extend(["", *_history(cycle, run)])
    if run.get("notes"):
        lines.extend(["", "## 辅助评审意见", "", "以下内容仅供参考，未参与准出判定。", ""])
        lines.extend("- " + _md(note) for note in run["notes"])
    return dict(id=report_id, passed=passed, failed=failed, unverified=unverified, total=total,
                eligible=eligible, blockers=blockers, markdown="\n".join(lines) + "\n")


def render_report(cycle, run):
    """Render only the frozen report and subsequent decisions for that exact report."""
    report = run.get("report")
    if not report:
        raise Conflict("本轮尚未生成测试报告。")
    appendix = []
    for entry in cycle.get("history", []):
        if (entry.get("report_id") == report["id"] and entry.get("run_id", run["id"]) == run["id"]):
            appendix.append(f"- {_md(entry['at'])} · {_md(entry['text'])}")
    signature = cycle.get("signature")
    if report["eligible"] and signature and (signature["report_id"], signature["run_id"], signature["build"]) == (
            report["id"], run["id"], run["build"]):
        appendix.append(f"- 人工准出签署 · {_md(signature['at'])} · 构建 {_md(signature['build'])}"
                        f" · {_md(signature['name'])} · {_md(signature['note'])}")
    if not appendix:
        return report["markdown"]
    return report["markdown"] + "\n## 人工处理记录\n\n" + "\n".join(appendix) + "\n"
