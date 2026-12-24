"""One atomic authorization, a frozen dependency graph and independent delegated cycles."""
from __future__ import annotations

import json
import logging
from graphlib import CycleError, TopologicalSorter
from typing import Annotated, Literal

from pydantic import Field

from . import batch_report, chat_cycle, controller_plan, cycle_store as store
from .design import Contract
from .storage import Conflict, encode, new_id, one

LOG = logging.getLogger(__name__)
SCHEMA = """
CREATE TABLE IF NOT EXISTS cycle_batches (
    id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects,
    request_key TEXT NOT NULL UNIQUE, fingerprint TEXT NOT NULL, manifest TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS project_batches ON cycle_batches(project_id);
CREATE INDEX IF NOT EXISTS batch_cycles ON test_cycles(json_extract(data,'$.batch_id'),project_id)
    WHERE json_extract(data,'$.batch_id') IS NOT NULL;
"""
DesignId = Annotated[str, Field(min_length=1, max_length=100)]
_PRIORITY = {"high": 0, "normal": 1, "low": 2}


class Requirement(Contract):
    design_id: DesignId
    design_revision: int = Field(ge=1)
    priority: Literal["high", "normal", "low"] = "normal"
    depends_on: list[DesignId] = Field(default_factory=list, max_length=19)


class Batch(store.DelegateOptions):
    requirements: list[Requirement] = Field(min_length=2, max_length=20)


def _ranks(requirements):
    """A prerequisite inherits the urgency of the most important task it unlocks."""
    graph = {r.design_id: r.depends_on for r in requirements}
    if len(graph) != len(requirements):
        raise Conflict("同一批次不能重复提交同一份需求。")
    if any(len(deps) != len(set(deps)) or set(deps).difference(graph) for deps in graph.values()):
        raise Conflict("请核对前置需求，不能重复或引用本批次以外的需求。")
    try:
        order = list(TopologicalSorter(graph).static_order())
    except CycleError:
        raise Conflict("前置需求存在循环依赖，请调整后再授权。") from None
    ranks = {r.design_id: _PRIORITY[r.priority] for r in requirements}
    for name in reversed(order):
        for dependency in graph[name]:
            ranks[dependency] = min(ranks[name], ranks[dependency])
    return ranks


def create(db, project, command, key, digest, logins):
    ranks = _ranks(command.requirements)
    identifier, created = new_id(), store.now()
    settings = command.model_dump(exclude={"title", "requirements", "chat"})
    unknown_build = not command.build.strip() and not command.build_path
    if unknown_build:
        settings["build"] = "未标记-" + identifier[:8]
    items = []
    for index, requirement in enumerate(command.requirements, 1):
        child = store.Delegate(**settings, design_id=requirement.design_id, design_revision=requirement.design_revision)
        try:
            cycle = store.new(db, project, child, logins=logins)
        except Conflict as exc:
            raise Conflict(f"第 {index} 份需求未能授权。{exc}") from None
        if unknown_build:
            cycle["build_source"] = "unknown"
        cycle.update(batch_id=identifier, _batch_chat=bool(command.chat))
        rank = ranks[requirement.design_id]
        items.append(dict(**requirement.model_dump(), cycle_id=cycle["id"], rank=rank))
        message = (f"批次 {identifier[:8]} · 第 {index} 份需求 · "
                   f"调度优先级 {('高', '普通', '低')[rank]} · {len(requirement.depends_on)} 项前置条件")
        store.record(cycle, message, run_id=cycle["runs"][0]["id"])
        controller_plan.change(cycle, message)
        store.save(db, cycle)
    manifest = dict(id=identifier, project_id=project, created_at=created, items=items,
                    title=command.title.strip() or f"批量全程测试 · {len(items)} 份需求",
                    environment=cycle["environment"], origin=cycle["origin"], entry_path=cycle["entry_path"],
                    allow_writes=cycle["allow_writes"], prepare_sessions=cycle["prepare_sessions"],
                    login_required=bool(command.login_id),
                    auto_regress=cycle["auto_regress"])
    if command.ui_agent:
        manifest["ui_agent"] = True
        if command.ui_vision:
            manifest["ui_vision"] = True
    if cycle.get("browser_origins"):
        manifest["browser_origins"] = cycle["browser_origins"]
    if command.chat:
        manifest["_chat"] = command.chat.model_dump()
    db.execute("INSERT INTO cycle_batches VALUES(?,?,?,?,?)", (identifier, project, key, digest, encode(manifest)))
    if command.chat:
        # Initial binding validates the whole proposal and must roll back all children on conflict.
        chat_cycle.publish_batch(db, project, manifest["_chat"], _snapshot(db, manifest, check=False))
    return identifier


def _manifest(db, project, identifier):
    return json.loads(one(db, "SELECT manifest FROM cycle_batches WHERE project_id=? AND id=?",
                          project, identifier)[0])


def _snapshot(db, manifest, *, check=True):
    # During a write only read the small projections persisted with the chat
    # children. Interactive reads additionally check for edited requirements.
    column = "data" if check else "json_extract(data,'$._batch_state')"
    rows = db.execute(f"""SELECT id,{column} FROM test_cycles
                         WHERE project_id=? AND json_extract(data,'$.batch_id')=?""",
                      (manifest["project_id"], manifest["id"]))
    states = {r[0]: r[1] for r in rows}
    items = []
    for pin in manifest["items"]:
        raw = states.get(pin["cycle_id"])
        if not raw:
            raise Conflict("批次任务与原授权范围不符。")
        data = json.loads(raw)
        if check:
            stale = store.stale(db, data) if data["status"] not in ("queued", "running") else ""
            items.append(batch_report.item(pin, data, stale))
        else:
            items.append(dict(**pin, **data, updated_at=manifest["created_at"]))
    return batch_report.combine(manifest, items)


def summaries(db, project):
    result = []
    for row in db.execute("SELECT manifest FROM cycle_batches WHERE project_id=? ORDER BY rowid DESC", (project,)):
        batch = _snapshot(db, json.loads(row[0]))
        batch.pop("items")
        result.append(batch)
    return result


def status(db, project, identifier):
    return _snapshot(db, _manifest(db, project, identifier))


def detail(db, project, identifier):
    batch = status(db, project, identifier)
    batch["markdown"] = batch_report.render(batch)
    return batch


def progress(db, cycle):
    # A deleted conversation or failed notification must not roll back test
    # evidence or cause a billable model request to be sent again.
    db.execute("SAVEPOINT batch_progress")
    try:
        project = cycle["project_id"]
        manifest = _manifest(db, project, cycle["batch_id"])
        chat_cycle.publish_batch(db, project, manifest["_chat"], _snapshot(db, manifest, check=False))
    except Exception:
        db.execute("ROLLBACK TO batch_progress")
        LOG.exception("Unable to refresh conversation for batch %s", cycle["batch_id"])
    finally:
        db.execute("RELEASE batch_progress")


def _sources(cycle):
    d = cycle["delegation"]
    return {part.strip() for text in (d["requirement"], *d["answers"])
            for line in text.splitlines() for part in line.split("。") if part.strip()}


def _authorized_predecessors(db, project, pins, candidate, cache):
    reports = {}
    for name in candidate["depends_on"]:
        cid = pins[name]["cycle_id"]
        if cid not in cache:
            prior = store.get(db, project, cid)
            report = prior["runs"][-1]["report"]
            valid = (prior["status"] in batch_report.PASSED and report and report["eligible"]
                     and not store.stale(db, prior))
            cache[cid] = report["id"] if valid else None
        if not cache[cid]:
            return None
        reports[name] = cache[cid]
    return reports


def dependency_issue(db, cycle):
    """A pause or restart cannot silently rebind in-flight work to a different report."""
    manifest = _manifest(db, cycle["project_id"], cycle["batch_id"])
    pins = {p["design_id"]: p for p in manifest["items"]}
    candidate = pins[cycle["delegation"]["design_id"]]
    actual = _authorized_predecessors(db, cycle["project_id"], pins, candidate, {})
    if actual != cycle["runs"][-1]["prerequisite_reports"]:
        return "前置需求报告已变更或不再有效。请核对最新结果并重新发起测试。"
    return ""


def next_ready(db, *, companion=False):
    """Choose under BEGIN IMMEDIATE. A second worker may only join the same isolated batch."""
    active = db.execute("""SELECT data FROM test_cycles
                           WHERE status IN ('paused','running') AND json_extract(data,'$._active')=1
                           LIMIT 2""").fetchall()
    if len(active) > 1 or (companion and not active):
        return None
    busy = None
    if active:
        busy = json.loads(active[0][0])
        if not busy.get("batch_id") or busy["allow_writes"] or busy.get("login_required"):
            return None
    # Keep FIFO across batches and single tasks. A waiting dependency must never
    # hold the head of this queue, even after a restart or a failed regression.
    queue = db.execute("""SELECT id,project_id,json_extract(data,'$.batch_id') AS batch_id
                          FROM test_cycles WHERE status='queued' ORDER BY updated_at,rowid""").fetchall()
    pending = {r["id"] for r in queue}
    visited = set()
    cache = {}
    for row in queue:
        bid = row["batch_id"]
        if bid in visited or (busy and bid != busy["batch_id"]):
            continue
        project = row["project_id"]
        if not bid:
            return store.get(db, project, row["id"])
        visited.add(bid)
        manifest = _manifest(db, project, bid)
        pins = {p["design_id"]: p for p in manifest["items"]}
        for pin in sorted(pins.values(), key=lambda p: p["rank"]):
            if pin["cycle_id"] not in pending:
                continue
            reports = _authorized_predecessors(db, project, pins, pin, cache)
            if reports is None:
                continue
            child = store.get(db, project, pin["cycle_id"])
            if busy:
                if child["allow_writes"] or child.get("login_required"):
                    continue
                # Let one sibling publish any overlapping scenarios before
                # designing the next. This is a soft wait, never a dependency.
                if busy["delegation"]["stage"] != "execution" and _sources(busy) & _sources(child):
                    continue
            run = child["runs"][-1]
            run.setdefault("prerequisite_reports", reports)
            reason = "前置需求已通过" if reports else "无前置依赖"
            reason += "，与同批只读任务并行推进" if busy else "，按优先级开始推进"
            controller_plan.change(child, reason)
            store.record(child, reason, run_id=run["id"])
            return child
    return None
