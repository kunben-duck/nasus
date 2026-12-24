"""Local assertion triage, issue lifecycle and immutable per-build release evidence."""
from __future__ import annotations

import html
import re
from collections import Counter

from . import (browser_scope, case_quality, cycle_intent, cycle_runner, cycle_ui, delegate_acceptance, delegate_assertions, delegate_coverage,
               delegate_explore, delegate_html, delegate_http)
from .storage import Conflict

_STATES = {"pending": "待确认提单", "open": "待处理", "working": "处理中", "fixed": "待验证",
           "reopened": "已重开", "closed": "已验证关闭"}
_STATUS = {"passed": "通过", "failed": "失败", "unverified": "未验证"}
_RUNS = {"initial": "初测", "regression": "回归", "retry": "重试", "supplement": "补测"}
_ACTIVE = {"open", "working", "reopened"}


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
                       or not delegation["review"] or not delegation.get("criteria")
                       or delegation["reused"] + delegation["generated"] != len(current)):
        blockers.append("全程测试尚未完成需求覆盖与用例复核")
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
    if run.get("network_source_run") and not browser_scope.matches_evidence(cycle, run):
        blockers.append("服务补授权前的执行证据与原运行不一致")
    if not run.get("native_page_network") and run.get("browser_origins", []) != cycle.get("browser_origins", []):
        blockers.append("本轮浏览器服务范围与当前授权不一致")
    if run.get("read_source_run"):
        from . import delegate_grant
        if not delegate_grant.matches_evidence(cycle, run):
            blockers.append("补授权前的只读结果与原运行证据不一致")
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
            if status == "passed" and cycle.get("ui_agent") and case.get("auto_ui"):
                from . import cycle_ui_agent
                if not cycle_ui_agent.covered(case, row.get("ui_decisions"), provisional=row.get("ui_provisional"),
                                              title_steps=row.get("ui_title_steps")):
                    status, summary = "unverified", "缺少与浏览器步骤对应的主控模型决策证据。"
            if row and any(n["severity"] == "blocked" for n in row.get("network", [])):
                status = "unverified"
            if case.get("auto_ui") and status != "unverified":
                try:
                    cycle_ui.check_coverage(case["steps"], case["content"], cycle["entry_path"])
                except (ValueError, KeyError, TypeError):
                    status, summary = "unverified", "操作和断言未完整覆盖已确认用例"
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
        if cid in run.get("retained_case_ids", []):
            continue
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


def _network(run, assessed):
    if run.get("native_page_network") and any(cycle_ui.browser_case(case) for case, *_ in assessed):
        return ["", "页面请求由浏览器原生处理。读写授权仅约束 Agent 操作，页面脚本仍可能自行提交数据。"]
    lines = []
    if run.get("browser_origins"):
        lines.extend(["", "已授权的额外浏览器服务 · " + "、".join(map(_md, run["browser_origins"]))])
    if run.get("network_source_run"):
        retained = [case["number"] for case, *_ in assessed if case["case_id"] in run["retained_case_ids"]]
        lines.extend(["", "补充服务授权后沿用原测试设计。上次运行 " + _md(run["network_source_run"]) + "。"])
        if retained:
            lines.append("以下用例沿用同一构建标识下的原始证据，未重复执行。 " + _md("、".join(retained)))
    rows = [(case["number"], item) for case, result, *_ in assessed if result
            for item in result.get("network", [])]
    if rows:
        lines.extend(["", "## 浏览器服务访问诊断", "",
                      "以下请求均未放行。非关键资源仅记录告警，业务结果仍须通过全部断言。", "",
                      "| 用例 | 浏览器步骤 | 阶段 | 请求 | 来源 | 处理 |", "| --- | --- | --- | --- | --- | --- |"])
        for number, item in rows:
            reason = ("非关键资源告警" if item["severity"] == "warning" else
                      "受阻，需核对服务授权" if item["grantable"] else "受阻，不可扩展授权")
            lines.append(_row(number, item["step"], browser_scope.PHASES[item["phase"]],
                              item["method"] + " · " + item["resource_type"], item["origin"] or "不可用", reason))
    return lines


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
        if row and row.get("source_run_id"):
            title += f"（沿用只读证据 · 运行 {row['source_run_id']}）"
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


def _assertions(cycle, case):
    """Recheck the frozen plan against the original steps, without operating the target."""
    plan = case["steps"]
    try:
        if case.get("auto_ui") and case.get("plan_source") == "model":
            suggestions = plan[1:]
            # The compiler expands hash-only URL checks relative to the entry.
            for i, step in enumerate(suggestions):
                if step["action"] == "expect_url" and "#/" in step["path"]:
                    expected = case["content"]["steps"][step["source_step"] - 1]["expected"]
                    if step["path"] not in expected:
                        suggestions[i] = dict(step, path="#" + step["path"].partition("#")[2])
            original = cycle_intent.validate(case["content"], cycle["entry_path"], suggestions)
        elif case.get("auto_ui"):
            original = cycle_intent.plan(case["content"], cycle["entry_path"])
        elif cycle["delegation"].get("html_probe"):
            original = delegate_html.plan(cycle, dict(content=case["content"], source=case["basis"]))
        else:
            source = delegate_http.read_source(cycle["delegation"], case["basis"])
            original = delegate_http.plan(case["content"], source, allow_writes=cycle.get("allow_writes", False))
    except (ValueError, KeyError, TypeError, IndexError):
        return {}
    if (not cycle_runner._same(plan, original)
            or not delegate_assertions.matches(cycle["delegation"], case.get("basis"), plan)):
        return {}
    indices = {}
    for index, op in enumerate(plan, 1):
        if op["method"] != "UI":
            indices[index] = [index]
        elif op["action"].startswith("expect_"):
            indices.setdefault(op["source_step"], []).append(index)
    return indices


def _status(values):
    if "failed" in values:
        return "failed"
    return "passed" if values and all(v == "passed" for v in values) else "unverified"


def _coverage(cycle, assessed, blockers):
    d = cycle.get("delegation")
    if not d or not (d.get("p6") or "coverage" in d):
        return None  # Pre-P6 cycles were admitted without a step map.
    cases = cycle["cases"]
    rules = d.get("criteria") or []
    brief = "\n".join([d.get("requirement", ""), *d["answers"]])
    rows = [dict(source=c.get("basis", ""), content=c["content"]) for c in cases]
    if d.get("deferred_questions") or d.get("deferred_criteria"):
        blockers.append("存在未验证的验收条件和覆盖缺口，不能准出")
    deferred = [dict(criterion=item["rule"], checks=[], status="unverified") for item in d.get("deferred_criteria", [])]
    bindings = delegate_coverage.links(rules, rows)
    if "exploration" in d:
        try:
            drafts = [dict(point=c["point"], source=c["basis"], content=c["content"]) for c in cases]
            delegate_explore.verify(cycle, drafts)
            complete = all(c.get("explored_path") == link["path"]
                           for c, link in zip(cases, d["exploration"]["links"], strict=True))
        except (Conflict, ValueError, KeyError, TypeError):
            complete = False
    elif d.get("html_probe"):
        probe = delegate_html.probe(cycle)
        complete = bool(probe and len(cases) == 1 and rules == [probe["source"]])
    else:
        full = [*rules, *(item["rule"] for item in d.get("deferred_criteria", []))]
        complete = delegate_coverage.checklist(brief, full, answers=d["answers"]) == full
    expected = [dict(criterion=rule, checks=[dict(case_id=cases[v["row"]]["case_id"], step=v["step"])
                                             for v in bound]) for rule, bound in zip(rules, bindings)]
    grounded = (delegate_acceptance.valid(d) if d.get("p7") else
                all(case_quality.quoted(rule, brief) for rule in rules))
    if (not rules or not grounded
            or not cycle_runner._same(expected, d.get("coverage"))
            or not complete):
        blockers.append("验收条件与用例步骤的关联缺失或已变化")
        return [dict(criterion=rule, checks=[], status="unverified") for rule in rules] + deferred
    evidence = {}
    for case, row, status, _ in assessed:
        for step, indices in _assertions(cycle, case).items():
            # Never use a click, the opening frame, an earlier run or a missing
            # assertion as a positive observation for this source step.
            actual = row["steps"] if row and status != "unverified" else []
            values = [actual[i - 1]["status"] if i <= len(actual) else "unverified" for i in indices]
            observed = [i for i in indices if i <= len(actual)]
            evidence[case["case_id"], step] = dict(assertions=observed, status=_status(values))
    for i, rule in enumerate(expected, 1):
        for check in rule["checks"]:
            check.update(evidence.get((check["case_id"], check["step"]), dict(assertions=[], status="unverified")))
        rule["status"] = _status([c["status"] for c in rule["checks"]])
        if rule["status"] != "passed":
            blockers.append(f"验收条件 {i} {_STATUS[rule['status']]}")
    return expected + deferred


def _delegated_scope(cycle, coverage, assessed=()):
    d = cycle["delegation"]
    lines = ["", "## 需求分析与用例复核", "",
             f"- 需求 {_md(d['design_id'])} · v{d['design_revision']} · 补充 {len(d['answers'])} 次",
             "- 可测性 " + _md(d["summary"]), "- 质量复核 " + _md(d["review"]),
             f"- nasus 自动纳入 {d['generated']} 条，复用已确认用例 {d['reused']} 条"]
    if d["code_summary"]:
        lines.append("- 代码影响 " + _md(d["code_summary"]))
    lines.extend("- 风险 " + _md(item) for item in d["risks"])
    if d.get("decisions"):
        lines.extend(["", "### 业务决策与澄清记录", "",
                      "| 编号 | 业务问题 | 决策 | 来源 | 状态 |", "| --- | --- | --- | --- | --- |"])
        for r in d["decisions"]:
            source = dict(user="用户确认", requirement="需求原文", history="历史澄清", automatic="自主处理")
            status = dict(resolved="已解决", excluded="已排除", superseded="已更新", pending="待核对")
            lines.append(_row(r["id"], r["question"], r["answer"], source[r["source"]], status[r["status"]]))
    if d.get("strategies"):
        lines.extend(["", "### 自主测试设计与策略推导", "",
                      "| 条件 | 来源 | 设计状态 | 操作 | 预期 | 说明 |", "| --- | --- | --- | --- | --- | --- |"])
        for item in d["strategies"]:
            status = dict(designed="已设计", pending="待复核", unsupported="执行受限", retrying="纠错中")
            lines.append(_row(item["id"], "本机" if item["source"] == "local" else "模型",
                              status[item["status"]], item.get("action", ""), item.get("expected", ""), item["reason"]))
        for item in d["strategies"]:
            for attempt in item.get("history", []):
                lines.append("- " + _md(f"{item['id']} · 第 {attempt['attempt']} 次策略核验 · "
                                        + attempt["reason"] + " " + attempt["suggestion"]))
    if d.get("scenarios"):
        from . import delegate_environment
        lines.extend(["", "### 场景依赖与隔离", "",
                      "| 条件 | 业务规则 | 操作类型 | 前置场景 | 结论 | 依据及建议 |", "| --- | --- | --- | --- | --- | --- |"])
        results = {c["criterion"]: c["status"] for c in coverage or []}
        for item in d["scenarios"]:
            label = {"dependent": "受前置影响", "blocked": "未执行"}.get(item["status"])
            label = label or _STATUS.get(results.get(item["rule"]), "未验证")
            access = {"write": "写入", "read": "只读"}.get(item.get("access"), "待核对")
            detail = item["reason"] + " " + item["suggestion"]
            if env := item.get("environment"):
                detail += " · 计划" + delegate_environment.describe(env)
            lines.append(_row(item["id"], item["rule"], access, "、".join(item["depends_on"]) or "无",
                              label, detail))
        errors = {case["case_id"]: summary[:320] for case, _, status, summary in assessed
                  if status != "passed" and summary}
        reasons = {row["criterion"]: next((errors[check["case_id"]] for check in row["checks"]
                                          if check["case_id"] in errors), "") for row in coverage or []}
        observations = []
        for item in d["scenarios"]:
            observed = dict(item)
            if item["status"] == "ready" and results.get(item["rule"]) in {"failed", "unverified"}:
                failed = results[item["rule"]] == "failed"
                fallback = "断言失败" if failed else "未获得通过证据，请核对执行节点。"
                observed.update(execution_status="failed" if failed else "blocked",
                                execution_reason=reasons.get(item["rule"]) or fallback)
            observations.append(observed)
        if causes := delegate_environment.impacts(observations):
            lines.extend(["", "### 受限根因及影响范围", "",
                          "| 原因 | 直接影响 | 连带影响 | 建议 |", "| --- | --- | --- | --- |"])
            for group in causes:
                lines.append(_row(group["reason"], "、".join(group["roots"]),
                                  "、".join(group["affected"]) or "无", group["suggestion"]))
    if d.get("deferred_questions"):
        lines.extend(["", "### 待核对规则与覆盖缺口", ""])
        lines.extend("- " + _md(question) for question in d["deferred_questions"])
        lines.extend("- 未执行 " + _md(item["card"]["id"] + " · " + item["rule"])
                     for item in d.get("deferred_criteria", []))
    explored = "exploration" in d
    if explored:
        lines.extend(["", "### 自主探索范围", "", "- 原始目标 " + _md(d["requirement"]),
                      "- 以下检查由已授权页面中的可见链接生成，只验证实际导航与链接声明的路径一致。"])
    if d.get("repairs"):
        lines.extend(["", "### 自动纠错与规划调整", ""])
        lines.extend("- " + _md(message) for message in d["repairs"])
    if d.get("p7") and delegate_acceptance.valid(d):
        lines.extend(["", "### 导航检查与探索依据" if explored else "### 验收条件与需求原文", "",
                      "| 编号 | 导航检查 | 探索依据 | 复核说明 |" if explored else
                      "| 编号 | 验收条件 | 对应原文 | 复核说明 |", "| --- | --- | --- | --- |"])
        for card in d["acceptance"]:
            for i, span in enumerate(card["evidence"], 1):
                origin = f"{span['source']} · 第 {span['start'] + 1} 至 {span['end']} 字 · {span['quote']}"
                if card.get("assertions"):
                    origin = f"片段 {i} · " + origin
                lines.append(_row(card["id"], card["statement"], origin, card["reason"]))
        if any(card.get("assertions") for card in d["acceptance"]):
            labels = dict(cycle_ui.LABELS, expect_status="核对 HTTP 状态码", expect_json="核对 JSON 字段")
            lines.extend(["", "### 结构化断言与原文依据", "",
                          "| 断言编号 | 原步骤 | 断言 | 对象 | 预期值 | 本项原文片段 |",
                          "| --- | --- | --- | --- | --- | --- |"])
            for card in d["acceptance"]:
                for check in card["assertions"]:
                    expected = check["value"] or ("非空" if check["type"] == "expect_reply" else "—")
                    lines.append(_row(check["id"], check["step"], labels[check["type"]], check["selector"] or "—",
                                      expected, "、".join(map(str, check["evidence"]))))
    if coverage is not None:
        numbers = {c["case_id"]: c["number"] for c in cycle["cases"]}
        lines.extend(["", "### 验收条件与断言证据", "",
                      "| 序号 | 验收条件 | 结论 | 用例 | 原步骤 | 本轮断言步骤 | 断言结果 |",
                      "| --- | --- | --- | --- | --- | --- | --- |"])
        identities = [card["id"] for card in d.get("acceptance", [])]
        identities.extend(r["card"]["id"] for r in d.get("deferred_criteria", []))
        for i, item in enumerate(coverage, 1):
            label = identities[i - 1] if d.get("deferred_criteria") and i <= len(identities) else i
            fields = (label, item["criterion"], _STATUS[item["status"]])
            if not item["checks"]:
                lines.append(_row(*fields, "无有效关联", "—", "—", "未验证"))
            for check in item["checks"]:
                indices = "、".join(map(str, check["assertions"])) or "—"
                lines.append(_row(*fields, numbers[check["case_id"]], check["step"], indices, _STATUS[check["status"]]))
    lines.extend(["", "| 用例 | 纳入方式 | 探索依据 |" if explored else "| 用例 | 纳入方式 | 原文依据 |",
                  "| --- | --- | --- |"])
    for case in cycle["cases"]:
        origin = "复用" if case["reused"] else "自动生成"
        if sibling := case.get("batch_source_cycle_id"):
            origin = f"复用本批周期 {sibling} 的用例设计，独立执行"
        if prior := case.get("based_on"):
            origin = f"基于 {prior['case_id']} v{prior['revision']} 另建"
        lines.append(_row(case["number"], origin, case.get("basis", "无有效依据")))
    return lines


def _controller(plan):
    labels = {"done": "完成", "blocked": "受阻", "failed": "失败", "skipped": "跳过",
              "pending": "待执行", "running": "执行中", "unverified": "未验证"}
    origin = "主控模型排序" if plan["source"] == "model" else "本机规划"
    lines = ["", f"## 主控计划 · 第 {plan['revision']} 版", "", origin + " · " + _md(plan["strategy"]), "",
             "| 任务 | 技能与版本 | 状态 | 说明 |", "| --- | --- | --- | --- |"]
    for task in plan["tasks"]:
        lines.append(_row(task["title"], task["skill_name"] + " " + task["version"],
                          labels[task["status"]], task["reason"] or "—"))
    lines.append("")
    lines.extend(f"- 第 {item['revision']} 版 · " + _md(item["reason"]) for item in plan["changes"])
    return lines


def _authentication(run, assessed):
    """Explain local recovery decisions without copying login page or transport data."""
    from .cycle_login_state import diagnostic

    rows = []
    phases = {"open": "打开页面", "prepare": "准备会话", "action": "执行操作",
              "idle": "核对窗口", "http": "接口请求", "confirm": "确认登录"}
    numbers = {case["number"] for case, *_ in assessed}

    def add(raw, label, outcome):
        item = diagnostic(**raw)
        position = phases[item["phase"]]
        if "step" in item:
            position += f" · 第 {item['step']} 步"
        reason = item["message"]
        if "status" in item:
            reason += f"（HTTP {item['status']}）"
        rows.append(_row(label, position, outcome, item["code"], reason))

    for record in run.get("login_interruptions", []):
        if isinstance(record, dict):
            number = record.get("case_number")
            add(record, number if isinstance(number, str) and number in numbers else "本轮任务", "暂停后重新确认")
    for case, result, *_ in assessed:
        for record in (result or {}).get("login_observations", []):
            if isinstance(record, dict):
                add(record, case["number"], "自动复核")
    lines = ["", "## 统一认证", "", "本轮使用已确认的专用登录窗口。认证复核不替代业务断言。"]
    if rows:
        lines += ["", "| 范围 | 阶段 | 处理 | 诊断代码 | 依据 |", "| --- | --- | --- | --- | --- |", *rows]
    return lines


def make_report(cycle, run):
    """Build a frozen assessment. Model notes and historical passes never enter the gate."""
    assessed, blockers = _evaluate(cycle, run)
    coverage = _coverage(cycle, assessed, blockers)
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
    lines.extend(_network(run, assessed))
    if cycle.get("login_required"):
        lines.extend(_authentication(run, assessed))
    if cycle.get("ui_agent"):
        from . import cycle_ui_agent
        lines.extend(cycle_ui_agent.report(assessed))
    if cycle.get("delegation"):
        lines.extend(_delegated_scope(cycle, coverage, assessed))
    if run.get("plan"):
        lines.extend(_controller(run["plan"]))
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
    report = dict(id=report_id, passed=passed, failed=failed, unverified=unverified, total=total,
                  eligible=eligible, blockers=blockers, markdown="\n".join(lines) + "\n")
    if coverage is not None:
        report["coverage"] = coverage
    return report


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
