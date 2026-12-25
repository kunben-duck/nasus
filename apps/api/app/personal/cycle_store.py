"""Versioned project test cycles. All mutations take place under BEGIN IMMEDIATE."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator

from . import browser_scope, chat_cycle, cycle_events, cycle_login, cycle_quality, cycle_runner, cycle_ui, preparation_report
from .agent_cases import EFFECTIVE_CASES
from .design import Contract
from .storage import Conflict, encode, new_id, one

SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS test_cycles (
    id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id),
    revision INTEGER NOT NULL, status TEXT NOT NULL, data TEXT NOT NULL,
    created_at TEXT NOT NULL, updated_at TEXT NOT NULL, next_check REAL
);
CREATE INDEX IF NOT EXISTS project_cycles ON test_cycles(project_id, updated_at DESC);
CREATE INDEX IF NOT EXISTS pending_cycles ON test_cycles(status, next_check);
CREATE TABLE IF NOT EXISTS cycle_receipts (
    key TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, cycle_id TEXT NOT NULL REFERENCES test_cycles(id)
);
""" + cycle_events.SCHEMA + """
PRAGMA user_version=9;
COMMIT;
"""


PlanStep = Annotated[cycle_runner.Step | cycle_ui.UiStep, Field(discriminator="method")]


class CaseRef(Contract):
    case_id: str = Field(min_length=1, max_length=100)
    revision: int = Field(ge=1)
    design_revision: int = Field(ge=1)


class Binding(CaseRef):
    steps: list[PlanStep] = Field(min_length=1, max_length=24)

    @field_validator("steps")
    @classmethod
    def one_mode(cls, steps):
        if any(step.method == "UI" for step in steps):
            if any(step.method != "UI" for step in steps):
                raise ValueError("不同类型的步骤需要放在不同用例中。")
            cycle_ui.validate_plan([step.model_dump() for step in steps])
        elif len(steps) > 12:
            raise ValueError("接口用例最多 12 步。")
        return steps


class Start(Contract):
    title: str = Field(min_length=1, max_length=120)
    environment: str = Field(min_length=1, max_length=80)
    build: str = Field(min_length=1, max_length=120)
    origin: str = Field(max_length=500)
    build_path: str = Field(default="", max_length=500)
    build_field: str = Field(default="build", max_length=120)
    auto_regress: bool
    auto_bug: bool
    allow_writes: bool
    parallel_review: bool
    authorized: bool
    browser_authorized: bool = False
    cases: list[Binding] = Field(min_length=1, max_length=50)

    @field_validator("title", "environment", "build")
    @classmethod
    def non_empty(cls, value):
        if not value.strip():
            raise ValueError("请填写周期名称、环境和构建。")
        return value.strip()


class AutoOptions(Contract):
    url: str = Field(min_length=1, max_length=2048)
    login_id: str = Field(default="", max_length=100)
    authorized: bool
    browser_authorized: bool
    title: str = Field(default="", max_length=120)
    environment: str = Field(default="", max_length=80)
    build: str = Field(default="", max_length=120)
    build_path: str = Field(default="", max_length=500)
    build_field: str = Field(default="build", max_length=120)
    auto_regress: bool = False
    allow_writes: bool = False
    auto_bug: bool = False
    model_planning: bool = False
    # Omit new opt-ins when false to keep old idempotency receipts byte-for-byte compatible.
    ui_agent: bool = Field(default=False, exclude_if=lambda value: not value)
    ui_vision: bool = Field(default=False, exclude_if=lambda value: not value)
    ui_screenshot: bool = Field(default=False, exclude_if=lambda value: not value)
    # Missing = legacy verify_new-only grant. An explicit empty string
    # binds DOM fallback to the controller. Never upgrade an old receipt.
    ui_visual_id: str | None = Field(default=None, max_length=100, exclude_if=lambda value: value is None)
    ui_controller_id: str | None = Field(default=None, min_length=1, max_length=100,
                                         exclude_if=lambda value: value is None)
    parallel_review: bool = False

    @model_validator(mode="after")
    def ui_consent(self):
        if self.ui_visual_id is not None and (not self.ui_screenshot or self.ui_visual_id.strip() != self.ui_visual_id):
            raise ValueError("使用视觉辅助前请核对视觉模型并单独授权发送裁剪截图。")
        if self.ui_vision and self.ui_screenshot:
            raise ValueError("脱敏示意图与裁剪截图只能选择一种。")
        images = self.ui_vision or self.ui_screenshot
        if (images or self.ui_controller_id) and not self.ui_agent:
            raise ValueError("请先授权主控模型执行 UI 操作。")
        if images and not self.ui_controller_id:
            raise ValueError("发送图像前请指定已授权的主控模型。")
        return self


class AutoStart(AutoOptions):
    cases: list[CaseRef] = Field(min_length=1, max_length=50)


class DelegateOptions(AutoOptions):
    prepare_sessions: bool = False
    chat: chat_cycle.ChatLink | None = Field(default=None, exclude_if=lambda value: value is None)
    auto_bug: bool = True
    include_code: bool = False
    remember: bool = True


class Delegate(DelegateOptions):
    design_id: str = Field(min_length=1, max_length=100)
    design_revision: int = Field(ge=1)


class ClarificationReply(Contract):
    id: str = Field(min_length=1, max_length=80)
    answer: str = Field(min_length=1, max_length=1000)


class WriteScope(Contract):
    confirm: bool
    run_id: str = Field(min_length=1, max_length=100)
    design_id: str = Field(min_length=1, max_length=100)
    design_revision: int = Field(ge=1)
    origin: str = Field(min_length=1, max_length=2048)
    entry_path: str = Field(min_length=1, max_length=2048)
    build: str = Field(min_length=1, max_length=120)
    prepare_sessions: bool = False


class Action(Contract):
    revision: int = Field(ge=1)
    action: Literal["pause", "resume", "retry", "regress", "file", "assign", "fixed",
                    "sign", "return", "supplement", "clarify", "continue_design", "reauth", "grant_writes"]
    write_scope: WriteScope | None = Field(default=None, exclude_if=lambda value: value is None)
    login_id: str = Field(default="", max_length=100)
    confirm_repeat: bool = False
    issue_id: str = Field(default="", max_length=100)
    owner: str = Field(default="", max_length=80)
    name: str = Field(default="", max_length=80)
    note: str = Field(default="", max_length=1000)
    replies: list[ClarificationReply] = Field(default_factory=list, max_length=100)
    build: str = Field(default="", max_length=120)
    report_id: str = Field(default="", max_length=100)
    browser_authorized: bool = False
    cases: list[Binding] = Field(default_factory=list, max_length=50)
    auto_cases: list[CaseRef] = Field(default_factory=list, max_length=50)


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def fingerprint(project, identifier, command):
    # Preserve receipts issued for HTTP-only commands before schema v10.
    fields = command.model_dump()
    if not fields["browser_authorized"]:
        del fields["browser_authorized"]
    if not fields.get("auto_cases"):
        fields.pop("auto_cases", None)
    for name in ("login_id", "confirm_repeat", "replies", "prepare_sessions"):
        if not fields.get(name):
            fields.pop(name, None)
    payload = json.dumps([project, identifier, fields], sort_keys=True, allow_nan=False)
    return hashlib.sha256(payload.encode()).hexdigest()


def replay(db, key, digest):
    row = db.execute("""SELECT cycle_id,fingerprint FROM cycle_receipts WHERE key=?
                       UNION ALL SELECT id,fingerprint FROM cycle_batches WHERE request_key=?""",
                     (key, key)).fetchone()
    if row and row["fingerprint"] != digest:
        raise Conflict("请求标识已用于其他操作，请刷新。")
    return row["cycle_id"] if row else None


def get(db, project, identifier):
    return json.loads(one(db, "SELECT data FROM test_cycles WHERE project_id=? AND id=?",
                          project, identifier)[0])


def summaries(db, project):
    return [dict(row, login_required=bool(row["login_required"])) for row in db.execute("""
        SELECT id,project_id,status,revision,created_at,updated_at,
               json_extract(data,'$.title') AS title, json_extract(data,'$.environment') AS environment,
               json_extract(data,'$.build') AS build, json_extract(data,'$.batch_id') AS batch_id,
                json_extract(data,'$.login_required') AS login_required,
               json_extract(data,'$.delegation.design_id') AS design_id,
               json_extract(data,'$.delegation.stage') AS stage
        FROM test_cycles WHERE project_id=? ORDER BY updated_at DESC, rowid DESC""", (project,))]


def save(db, cycle, *, bump=True):
    if cycle.get("_pending_write_grant") and not cycle.get("_active"):
        from . import delegate_grant
        delegate_grant.checkpoint(db, cycle)
        bump = True
    initial = not cycle["revision"]
    cycle["revision"] += int(bump)
    cycle["updated_at"] = now()
    notify_batch = False
    if cycle.get("_batch_chat"):
        from . import batch_report
        # Only changes visible on the chat card should load sibling progress.
        state = batch_report.item({}, cycle, "")
        state.pop("updated_at")
        notify_batch = not initial and cycle.get("_batch_state") != state
        cycle["_batch_state"] = state
    watch = cycle["status"] == "waiting_fix" and cycle["auto_regress"]
    db.execute("""INSERT INTO test_cycles VALUES(?,?,?,?,?,?,?,?)
        ON CONFLICT(id) DO UPDATE SET revision=excluded.revision, status=excluded.status,
        updated_at=excluded.updated_at, data=excluded.data,
        next_check=CASE WHEN excluded.next_check IS NULL THEN NULL ELSE coalesce(next_check,0) END""",
        (cycle["id"], cycle["project_id"], cycle["revision"], cycle["status"], encode(cycle),
         cycle["created_at"], cycle["updated_at"], 0 if watch else None))
    if cycle.get("chat"):
        chat_cycle.publish(db, cycle)
    elif notify_batch:
        from . import cycle_batches
        cycle_batches.progress(db, cycle)


def candidates(db, project, ids=None):
    query = """SELECT c.id AS case_id,c.number,d.id AS design_id,d.revision AS design_revision,
        d.requirement,p.title AS point,r.revision,r.content""" + EFFECTIVE_CASES + " AND r.confirmed=1"
    params = [project]
    if ids:
        # Freeze the entire scope in one query without relying on SQLite's
        # platform-dependent limit on the number of bound variables.
        query += " AND c.id IN (SELECT value FROM json_each(?))"
        params.append(encode(list(ids)))
    for row in db.execute(query + " ORDER BY d.updated_at DESC,c.rowid", params):
        yield {**dict(row), "content": json.loads(row["content"]),
               "number": row["number"] or "TC-" + row["case_id"][:12]}


def stale(db, cycle):
    if cycle["signature"]:
        return ""
    try:
        browser_scope.authorized(cycle)
    except Conflict as exc:
        return str(exc)
    if cycle.get("batch_id") and cycle["runs"][-1].get("prerequisite_reports") and not cycle["runs"][-1]["report"]:
        from . import cycle_batches
        if reason := cycle_batches.dependency_issue(db, cycle):
            return reason
    if "delegation" in cycle:
        from . import delegate_store
        reason = delegate_store.stale(db, cycle)
        if reason or delegate_store.preparing(cycle):
            return reason
    if cycle["status"] == "waiting_fix" and "_skills" in cycle:
        from . import controller_plan
        try:
            controller_plan.check_execution(cycle)
        except Conflict as exc:
            return str(exc)
    expected = {case["case_id"]: case for case in cycle["cases"]}
    current = list(candidates(db, cycle["project_id"], expected))
    if len(current) != len(expected) or any(
            any(expected[c["case_id"]][k] != v for k, v in c.items()) for c in current):
        return "已确认用例或需求版本发生变化。请核对最新内容并新建测试周期。"
    return ""


def detail(db, project, identifier):
    cycle = get(db, project, identifier)
    preparation_report.restore(cycle)
    if cycle.get("delegation"):
        from . import delegate_grant, model_diagnostics
        if cycle.get("_pending_write_grant"):
            cycle["write_grant_pending"] = True
        elif delegate_grant.available(cycle):
            cycle["can_grant_writes"] = True
            # Older blocked cycles persisted advice that a new cycle was mandatory.
            for group in ("scenarios", "strategies"):
                for item in cycle["delegation"].get(group, []):
                    if item.get("code") == "write_denied":
                        item["suggestion"] = "可在下方确认补充写入授权，沿用本周期继续核验。"
        if items := model_diagnostics.history(db, identifier):
            cycle["delegation"]["field_diagnostics"] = items
    if cycle.get("delegation", {}).get("scenarios") and cycle["cases"]:
        from . import delegate_runtime
        delegate_runtime.refresh(cycle)
    if scenarios := cycle.get("delegation", {}).get("scenarios"):
        from . import delegate_environment
        if impacts := delegate_environment.impacts(scenarios):
            cycle["delegation"]["impacts"] = impacts
    reason = stale(db, cycle)
    if reason and cycle["status"] not in ("queued", "running"):
        cycle.update(status="stale", stale_reason=reason, watch_message="")
    if reason:
        cycle.pop("can_grant_writes", None)
    if cycle["status"] == "blocked" and cycle.get("delegation"):
        from . import delegate_store
        if delegate_store.can_continue(cycle):
            cycle["delegation"].update(can_continue=True, issue="现有需求已明确测试操作和预期，无需继续回答下列问题。")
        elif delegate_store.can_recheck(cycle):
            d = cycle["delegation"]
            if delegate_store.design_gap(d):
                d.update(can_recheck=True, can_redesign=True,
                         issue="旧版未能补齐测试步骤，可沿用已有回答重新推导操作与断言。")
            else:
                d.update(can_recheck=True, issue="检测到旧版澄清记录，可直接复核之前的回答，无需重复填写。")
    if diagnostic := cycle.get("_preparation_report"):
        cycle["preparation_report"] = dict(diagnostic, current=preparation_report.stopped(cycle))
    return {k: v for k, v in cycle.items() if not k.startswith("_")}


def bind(db, cycle, items, *, browser_authorized=False):
    cases = cycle["cases"]
    ids = [item.case_id for item in items]
    if "delegation" not in cycle and len(cases) + len(ids) > 50:
        raise Conflict("每个周期最多选择 50 条不同用例。")
    if len(set(ids + [c["case_id"] for c in cases])) != len(cases) + len(ids):
        raise Conflict("同一周期不能重复纳入同一用例。")
    if not items:
        return
    available = {c["case_id"]: c for c in candidates(db, cycle["project_id"], ids)}
    for item in items:
        c = available.get(item.case_id)
        if not c or (item.revision, item.design_revision) != (c["revision"], c["design_revision"]):
            raise Conflict("只能执行当前项目中已确认且版本匹配的用例，请刷新。")
        if cycle.get("auto_ui"):
            if not browser_authorized or isinstance(item, Binding):
                raise Conflict("自主测试需授权浏览器操作和本机画面记录。")
            cases.append({**c, "auto_ui": True, "steps": [], "plan_error": "", "plan_source": ""})
            cycle["browser_authorized"] = True
            continue
        if item.steps[0].method == "UI":
            if not browser_authorized:
                raise Conflict("请先核对并授权浏览器操作和本机截图记录。")
            cycle["browser_authorized"] = True
        elif not cycle["allow_writes"] and any(step.method != "GET" for step in item.steps):
            raise Conflict("周期未授权写操作，仅允许 GET。")
        elif cycle.get("login_required") and any(step.html for step in item.steps):
            raise Conflict("HTML 可用性检查只允许无登录的直接请求。")
        cases.append({**c, "steps": [step.model_dump() for step in item.steps]})


def record(cycle, text, **refs):
    cycle["history"].append(dict(at=now(), text=text, **refs))


def queue(cycle, kind, build, reason):
    priority = {i["case_id"] for i in cycle["issues"] if i["state"] != "closed"}
    if cycle["runs"]:
        priority.update(r["case_id"] for r in cycle["runs"][-1]["results"] if r["status"] == "failed")
    run = dict(id=new_id(), kind=kind, build=build, reason=reason, started_at="", finished_at="",
               results=[], error="", notes=[], report=None, priority=sorted(priority),
               case_ids=[case["case_id"] for case in cycle["cases"]])
    if cycle.get("browser_authorized"):
        run["native_page_network"] = True
    if "_skills" in cycle:
        from . import controller_plan
        # A binding conflict must leave the last report as the most recent run.
        controller_plan.initialize({**cycle, "runs": [*cycle["runs"], run]})
    cycle["runs"].append(run)
    cycle.update(status="queued", build=build, watch_message="")
    record(cycle, reason + " · " + build, run_id=run["id"])


def _require_login(logins, project, origin, identifier):
    if not logins or not identifier:
        raise Conflict("请先完成本项目的统一认证登录。")
    try:
        logins.require(project, origin, identifier)
    except cycle_login.LoginRequired:
        raise Conflict("请先在本项目的被测系统专用窗口登录并确认。") from None


def new(db, project, command, *, logins=None):
    one(db, "SELECT id FROM projects WHERE id=?", project)
    if not command.authorized:
        raise Conflict("请先核对执行范围并授权测试。")
    if command.auto_regress and not command.build_path:
        raise Conflict("自动回归需要提供构建查询路径。")
    automatic = isinstance(command, AutoOptions)
    try:
        if automatic:
            origin, entry = (cycle_login.entry(command.url) if command.login_id else cycle_ui.entry_url(command.url))
        else:
            origin = cycle_runner.validate_origin(command.origin)
        if command.build_path:
            cycle_runner.validate_path(command.build_path)
            cycle_runner.validate_field(command.build_field)
            if not command.build_field:
                raise ValueError
    except ValueError:
        raise Conflict("请核对测试环境地址、构建查询路径和版本字段。") from None
    model_id = None
    if not isinstance(command, Delegate) and (command.parallel_review or (automatic and command.model_planning)):
        model_id = one(db, """SELECT coalesce(analyst,(SELECT id FROM models WHERE active=1))
                              FROM agent_settings""")[0]
        if not model_id:
            raise Conflict("用例理解或并行复核需要配置分析模型。可关闭模型选项后直接执行。")
    cycle = command.model_dump(exclude={"cases", "origin", "url", "design_id", "design_revision",
                                        "include_code", "remember", "login_id", "ui_controller_id"})
    if automatic and command.ui_visual_id and command.ui_visual_id == command.ui_controller_id:
        cycle["ui_visual_id"] = ""
    if cycle.get("ui_visual_id") and not db.execute(
            "SELECT 1 FROM models WHERE id=?", (cycle["ui_visual_id"],)).fetchone():
        raise Conflict("已选择的视觉模型不可用，请重新核对图像发送授权。")
    if automatic and command.login_id:
        _require_login(logins, project, origin, command.login_id)
        cycle.update(login_required=True, _login_id=command.login_id, login_resume="", login_message="")
    identifier = new_id()
    if automatic:
        host = origin.split("://", 1)[1]
        cycle.update(auto_ui=True, entry_path=entry,
                     title=command.title.strip() or ("自主 UI 测试 · " + host)[:120],
                     environment=command.environment.strip() or host[:80],
                     build=command.build.strip() or "未标记-" + identifier[:8],
                     build_source="probe" if command.build_path else ("manual" if command.build.strip() else "unknown"),
                     _bind_build=bool(command.build_path and not command.build.strip()))
    cycle.update(id=identifier, project_id=project, revision=0, created_at=now(), origin=origin,
                 browser_authorized=False,
                 issues=[], runs=[], cases=[], signature=None, history=[], stale_reason="", _model=model_id)
    if cycle.get("login_required"):
        record(cycle, "已授权本周期及回归使用本项目同源的专用登录窗口")
    if isinstance(command, Delegate):
        from . import delegate_store
        delegate_store.start(db, cycle, command)
    else:
        bind(db, cycle, command.cases, browser_authorized=command.browser_authorized)
        if cycle.get("ui_agent"):
            controller = one(db, """SELECT coalesce(controller,(SELECT id FROM models WHERE active=1),analyst)
                                    FROM agent_settings""")[0]
            if not controller:
                raise Conflict("模型驱动 UI 执行需要先配置主控模型。")
            cycle["_controller"] = controller
            cycle["_ui_authorization"] = browser_scope.agent_grant(cycle)
        queue(cycle, "initial", cycle["build"], "已授权自主 UI 测试" if automatic else "已授权初测")
        if cycle["browser_authorized"]:
            record(cycle, "已授权独立浏览器操作与本机画面记录 · " + ("允许 Agent 写入" if cycle["allow_writes"] else "Agent 仅做只读操作"))
    if cycle.get("ui_agent"):
        # Older text-only callers did not supply an ID. A supplied ID is a precondition,
        # never a request to override the controller resolved in this transaction.
        if (command.ui_controller_id or command.ui_vision or command.ui_screenshot) and (
                command.ui_controller_id != cycle["_controller"]):
            raise Conflict("主控模型已变更，未开始测试。请刷新后重新核对 UI 执行授权。")
        record(cycle, "已授权主控模型根据脱敏的页面控件和状态选择 UI 操作。本周期和回归可能多次调用模型并计费。")
        if "ui_visual_id" in cycle:
            target = "独立视觉模型" if cycle["ui_visual_id"] and cycle["ui_visual_id"] != cycle["_controller"] else "主控模型"
            record(cycle, f"已授权 DOM 依据不足时向{target}发送脱敏控件裁剪图，辅助识别新会话、输入框和发送入口。")
        elif cycle.get("ui_screenshot"):
            record(cycle, "仅在核验新会话时允许向同一主控模型发送指定操作控件和空输入框的裁剪截图。")
        elif cycle.get("ui_vision"):
            record(cycle, "核验新会话时，已允许向同一主控模型发送操作前后的脱敏 PNG 示意图，原始截图仅保存在本机。")
        else:
            record(cycle, "核验新会话时，截图仅在本机分析，只向主控模型发送画面变化摘要。")
    return cycle


def _can_watch_unverified(cycle, run):
    """Only a completed read-only attempt may wait for a different build.

    Missing plans, runtime setup failures and gaps in evidence require attention
    on this machine. Never repeat those jobs merely because a build changed.
    """
    if not (cycle["authorized"] and cycle["auto_regress"] and cycle["build_path"]) or cycle["allow_writes"]:
        return False
    results = run["results"]
    ids = {case["case_id"] for case in cycle["cases"]}
    if (not run["finished_at"] or run["build"] != cycle["build"] or cycle.get("_bind_build")
            or len(results) != len(ids) or ids != set(run.get("case_ids", ()))
            or {r["case_id"] for r in results} != ids
            or sum(r["status"] == "unverified" for r in results) != run["report"]["unverified"]):
        return False
    allowed = {"GET", "UI"} if cycle.get("browser_authorized") else {"GET"}
    return (all(r["steps"] and not r.get("runtime_unavailable") for r in results)
            and all(case["steps"] and all(s["method"] in allowed for s in case["steps"])
                    for case in cycle["cases"]))


def outcome(cycle):
    run = cycle["runs"][-1]
    report = run["report"]
    if cycle["stale_reason"]:
        return "stale"
    if report["eligible"]:
        return "awaiting_signoff"
    if any(n["severity"] == "blocked" for row in run["results"] for n in row.get("network", [])):
        return "blocked"
    if cycle.get("delegation", {}).get("deferred_questions") and not report["failed"]:
        return "blocked"
    if any(i["state"] == "pending" for i in cycle["issues"]):
        return "awaiting_issue"
    if run["error"] or (report["unverified"] and not _can_watch_unverified(cycle, run)):
        return "blocked"
    return "waiting_fix"


def check_action(db, cycle, command):
    state = cycle["status"]
    if command.write_scope and command.action != "grant_writes":
        raise Conflict("请通过补充写入授权单独确认授权范围。")
    if command.replies and (command.action != "clarify" or command.note.strip()):
        raise Conflict("逐题回答仅限当前澄清，不能和整轮补充同时提交。")
    if cycle["revision"] != command.revision or cycle["signature"]:
        raise Conflict("周期已变更或已准出，请刷新后查看。")
    if command.action != "pause" and (reason := stale(db, cycle)):
        raise Conflict(reason)
    if command.action in ("sign", "return"):
        run = cycle["runs"][-1]
        if (state != "awaiting_signoff" or not run["report"] or not run["report"]["eligible"]
                or command.report_id != run["report"]["id"] or not command.note.strip()
                or not cycle_quality.make_report(cycle, run)["eligible"]):
            raise Conflict("请核对当前可准出报告并填写决定说明。")
        if command.action == "sign" and not command.name.strip():
            raise Conflict("请填写准出人。")


def act(db, cycle, command, *, logins=None):
    check_action(db, cycle, command)
    preparation_report.restore(cycle)
    kind, note, state = command.action, command.note.strip(), cycle["status"]
    run = cycle["runs"][-1]
    if kind == "grant_writes":
        from . import delegate_grant
        delegate_grant.request(db, cycle, command)
        return
    if kind == "reauth":
        if (not cycle.get("login_required") or state != "waiting_login" or cycle.get("_active")
                or cycle["login_resume"] not in {"queued", "waiting_fix", "awaiting_signoff"}
                or command.cases or command.auto_cases):
            raise Conflict("当前任务不需要重新授权登录。")
        # Older checkpoints carry no write outcome. Require an explicit
        # acknowledgement unless the interrupted case is known not to have written.
        if (cycle["allow_writes"] and cycle["login_resume"] == "queued" and not command.confirm_repeat
                and cycle.get("login_diagnostic", {}).get("write_uncertain") is not False):
            raise Conflict("本轮可能已经写入数据，请核实中断用例并明确同意重新执行。")
        _require_login(logins, cycle["project_id"], cycle["origin"], command.login_id)
        cycle.update(_login_id=command.login_id, status=cycle["login_resume"], login_resume="", login_message="")
        cycle.pop("login_diagnostic", None)
        record(cycle, "已重新授权同源专用登录窗口，保留原测试范围与完成记录", run_id=run["id"])
        return
    if command.login_id or command.confirm_repeat:
        raise Conflict("只能在等待登录时重新绑定专用窗口。")
    if "delegation" in cycle:
        from . import delegate_store
        if command.cases or command.auto_cases:
            raise Conflict("全程测试仅可执行当前需求已复核的范围。")
        if delegate_store.preparing(cycle) and kind not in ("pause", "resume"):
            delegate_store.continue_design(cycle, command)
            return
    if kind == "continue_design":
        raise Conflict("当前任务不能按已有信息继续。")
    if command.auto_cases and (not cycle.get("auto_ui") or kind != "supplement"):
        raise Conflict("仅自主测试补测可追加已确认用例。")
    if kind == "pause" and state in ("queued", "running", "waiting_fix"):
        cycle.update(status="paused", _paused_from=state)
        record(cycle, "已暂停，已发出的请求会保留结果")
    elif kind == "resume" and state == "paused":
        previous = cycle.pop("_paused_from")
        cycle["status"] = "queued" if previous == "running" else previous
        record(cycle, "已恢复")
    elif kind == "retry" and (state == "blocked" or (state == "waiting_fix" and run["report"]["unverified"])):
        queue(cycle, "retry", cycle["build"], note or "人工确认重新执行")
    elif kind == "regress" and state in ("waiting_fix", "awaiting_signoff", "blocked"):
        build = command.build.strip()
        if not build or any(r["build"] == build for r in cycle["runs"]):
            raise Conflict("请填写未经本周期测试的新构建。")
        if cycle.get("auto_ui"):
            cycle.update(_bind_build=False, build_source="probe" if cycle["build_path"] else "manual")
        queue(cycle, "regression", build, note or "人工发起新构建回归")
    elif kind in ("file", "assign", "fixed") and state in ("awaiting_issue", "waiting_fix", "blocked"):
        cycle_quality.issue_action(cycle, command.model_dump(), now())
        cycle["status"] = outcome(cycle)
        issue = next(i for i in cycle["issues"] if i["id"] == command.issue_id)
        record(cycle, issue["id"] + " · " + issue["history"][-1]["text"], run_id=run["id"])
    elif kind in ("sign", "return"):
        refs = dict(run_id=run["id"], report_id=command.report_id)
        if kind == "sign":
            cycle["signature"] = dict(**refs, at=now(), build=run["build"], name=command.name.strip(), note=note)
            cycle["status"] = "released"
            record(cycle, "人工准出 · " + command.name.strip(), **refs)
        else:
            cycle["status"] = "returned"
            record(cycle, "退回补测 · " + note, **refs)
    elif kind == "supplement" and state == "returned" and note:
        if cycle.get("auto_ui") and (command.cases or not command.browser_authorized):
            raise Conflict("自主补测仅接受已确认用例，请核对并授权浏览器操作。")
        bind(db, cycle, command.auto_cases if cycle.get("auto_ui") else command.cases,
             browser_authorized=command.browser_authorized)
        queue(cycle, "supplement", cycle["build"], "补测 · " + note)
    else:
        raise Conflict("当前周期状态不支持此操作，请刷新并核对操作说明。")
