"""Live portfolio of the latest frozen run per requirement. Never creates a release decision."""
from __future__ import annotations

from .cycle_quality import _md, _row

PASSED = {"awaiting_signoff", "released"}
_LABELS = {"queued": "排队中", "running": "执行中", "paused": "已暂停", "blocked": "受阻",
           "waiting_login": "等待登录", "waiting_fix": "等待修复", "awaiting_issue": "待确认缺陷",
           "awaiting_signoff": "待人工准出", "released": "已准出", "returned": "已退回", "stale": "依据已变更",
           "attention": "待处理"}
_SUMS = ("passed", "failed", "unverified", "case_total", "reused", "criteria_total", "criteria_passed",
         "criteria_checked", "open_issues", "closed_issues", "regressions")


def item(pin, cycle, stale):
    d, run = cycle["delegation"], cycle["runs"][-1]
    status = "stale" if stale else cycle["status"]
    # A queued regression has no current verdict. Count each admitted case once,
    # and keep the prior report in the individual cycle for historical reference.
    report = run["report"] if status != "stale" else None
    total = len(run["case_ids"])
    coverage = report.get("coverage", []) if report else []
    reasons = {
        "stale": stale or cycle["stale_reason"], "waiting_login": cycle.get("login_message"),
        "blocked": d["issue"] or run["error"] or "存在未验证的用例，请核对执行证据。",
        "waiting_fix": cycle.get("watch_message") or "待修复后回归",
        "awaiting_issue": "有待确认的缺陷", "returned": "待补充测试", "paused": "可在子任务中恢复",
    }
    reason = reasons.get(status) or ""
    if status == "blocked" and d["questions"]:
        reason = d["questions"][0]
    sources = [c["batch_source_cycle_id"] for c in cycle["cases"] if c.get("batch_source_cycle_id")]
    closed = sum(issue["state"] == "closed" for issue in cycle["issues"])
    return dict(**pin, title=cycle["title"], status=status, stage=d["stage"], updated_at=cycle["updated_at"],
                build=run["build"], reason=reason, run_count=len(cycle["runs"]), run_id=run["id"],
                regressions=sum(r["kind"] == "regression" for r in cycle["runs"]),
                report_id=report["id"] if report else "", eligible=bool(report and report["eligible"]),
                case_total=total, passed=report["passed"] if report else 0, failed=report["failed"] if report else 0,
                unverified=report["unverified"] if report else total, reused=len(sources),
                reuse_sources=list(dict.fromkeys(sources)), criteria_total=len(d["criteria"]) + len(d.get("deferred_criteria", [])),
                criteria_passed=sum(c["status"] == "passed" for c in coverage),
                criteria_checked=sum(c["status"] in ("passed", "failed") for c in coverage),
                open_issues=len(cycle["issues"]) - closed, closed_issues=closed)


def combine(manifest, items):
    values = {key: sum(row[key] for row in items) for key in _SUMS}
    passed = {r["design_id"] for r in items if r["status"] in PASSED and r["eligible"]}
    blocked = {r["design_id"] for r in items if r["status"] not in {"running", "queued"} | PASSED}
    names = {row["design_id"]: str(i) for i, row in enumerate(items, 1)}
    for row in items:
        row["waiting_on"] = [p for p in row["depends_on"] if p not in passed] if row["status"] == "queued" else []
        if row["waiting_on"]:
            row["reason"] = "等待前置需求通过 · " + "、".join("第 " + names[p] + " 项" for p in row["waiting_on"])
    # A chain waiting on a blocked task is not active work. Do not keep showing
    # a running batch indefinitely when there is nothing the scheduler can start.
    while True:
        waiting = {row["design_id"] for row in items if blocked.intersection(row["waiting_on"])}
        if waiting <= blocked:
            break
        blocked.update(waiting)
    mixed = len({r["build"] for r in items if r["report_id"]}) > 1
    if any(r["status"] in ("running", "queued") and r["design_id"] not in blocked for r in items):
        status = "running"
    elif len(passed) < len(items) or mixed:
        status = "attention"
    else:
        status = "released" if all(r["status"] == "released" for r in items) else "awaiting_signoff"
    public = {k: v for k, v in manifest.items() if not k.startswith("_") and k != "items"}
    return dict(**public, **values, items=items, status=status, total=len(items), blocked=len(blocked),
                reported=sum(bool(row["report_id"]) for row in items), passed_requirements=len(passed),
                mixed_builds=mixed, updated_at=max(r["updated_at"] for r in items))


def _ratio(n, total):
    return f"{n}/{total}（{n / total:.1%}）" if total else "暂无可统计条件"


def render(batch):
    total = batch["total"]
    completed = batch["reported"]
    lines = [
        f"# {_md(batch['title'])} · 批量测试汇总报告", "",
        f"- 批次 {_md(batch['id'])} · {_LABELS[batch['status']]} · 更新于 {_md(batch['updated_at'])}",
        f"- 环境 {_md(batch['environment'])} · 入口 {_md(batch['origin'] + batch['entry_path'])}",
        f"- 统一授权 · {'允许写入' if batch['allow_writes'] else '只读'} · "
        f"{'已授权主控模型选择 UI 操作 · ' if batch.get('ui_agent') else ''}"
        f"{'已授权发送脱敏示意图 · ' if batch.get('ui_vision') else ''}"
        f"{'已授权 DOM 依据不足时发送控件裁剪图 · ' if 'ui_visual_id' in batch else ''}"
        f"{'已授权核验新会话时发送裁剪截图 · ' if batch.get('ui_screenshot') and 'ui_visual_id' not in batch else ''}"
        f"{'专用登录窗口' if batch['login_required'] else '匿名访问'} · "
        f"{'自动回归' if batch['auto_regress'] else '手动回归'}",
        f"- 本轮有报告 {completed}/{total} 份 · 通过 {batch['passed_requirements']} 份 · 待处理 {batch['blocked']} 份",
        f"- 已识别验收条件的验证覆盖率 {_ratio(batch['criteria_checked'], batch['criteria_total'])} · "
        f"通过率 {_ratio(batch['criteria_passed'], batch['criteria_total'])}",
        f"- 用例 {batch['case_total']} 条 · 通过 {batch['passed']} · 失败 {batch['failed']} · "
        f"未验证 {batch['unverified']} · 批内复用设计 {batch['reused']} 条",
        f"- 未关闭缺陷 {batch['open_issues']} 条 · 已验证关闭 {batch['closed_issues']} 条 · 回归 {batch['regressions']} 轮",
        "", "仅统计各需求最新一轮。复用的用例按需求分别执行、分别计数。签署决定保留在每份需求的测试周期内。",
    ]
    if batch.get("browser_origins"):
        lines.extend(["", "批次初始授权的额外浏览器服务 · " + "、".join(map(_md, batch["browser_origins"]))])
    if completed != total:
        lines += ["", f"**还有 {total - completed} 份需求没有当前有效报告，不能据此判定整批通过。**"]
    if batch["mixed_builds"]:
        lines += ["", "**各需求的构建标识不同，请核对部署版本并完成同一构建的回归。**"]
    lines += ["", "## 需求与执行结果", "",
              "| 序号 | 需求 | 版本 | 优先级 | 前置项 | 状态 | 验收通过 | 用例通过 / 失败 / 未验证 | 批内复用 | 未关闭缺陷 |",
              "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    refs = {row["design_id"]: str(i) for i, row in enumerate(batch["items"], 1)}
    cycles = {row["cycle_id"]: str(i) for i, row in enumerate(batch["items"], 1)}
    for i, r in enumerate(batch["items"], 1):
        lines.append(_row(i, r["title"], f"v{r['design_revision']}", {"high": "高", "normal": "普通", "low": "低"}[r["priority"]],
                          "、".join(refs[p] for p in r["depends_on"]) or "—", _LABELS[r["status"]],
                          _ratio(r["criteria_passed"], r["criteria_total"]),
                          f"{r['passed']} / {r['failed']} / {r['unverified']}", r["reused"], r["open_issues"]))
    lines += ["", "## 任务进度与证据索引"]
    for i, r in enumerate(batch["items"], 1):
        lines += ["", f"### {i}. {_md(r['title'])}", "",
                  f"- 需求 {_md(r['design_id'])} · 周期 {_md(r['cycle_id'])}",
                  f"- 构建 {_md(r['build'])} · 第 {r['run_count']} 轮 · {_md(r['report_id'] or '暂无本轮有效报告')}"]
        if r["reason"]:
            lines.append(f"- {_md(r['reason'])}")
        if r["reuse_sources"]:
            lines.append("- 复用来源 · " + "、".join("第 " + cycles[p] + " 项" for p in r["reuse_sources"] if p in cycles))
    return "\n".join(lines) + "\n"
