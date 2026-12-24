"""Desktop test scheduler. One owner per workspace, no network within a DB transaction."""
from __future__ import annotations

import json
import logging
import time
from threading import Event, Thread

from . import (browser_environment, cycle_batches, cycle_events, cycle_execution, cycle_login, cycle_quality, cycle_runner,
               cycle_store as store, delegate_store)
from .storage import Conflict, new_id

LOG = logging.getLogger(__name__)
WATCH_SECONDS = 30


def _read_build(cycle, logins):
    if cycle.get("login_required"):
        return logins.read_build(cycle)
    return cycle_runner.read_build(cycle["origin"], cycle["build_path"], cycle["build_field"])


def _stop_watch(db, cycle, reason):
    cycle.update(status="stale", stale_reason=reason, watch_message="", _active=False)
    store.record(cycle, reason, run_id=cycle["runs"][-1]["id"])
    store.save(db, cycle)


def check_build(cycle, logins=None):
    if cycle["build_path"]:
        actual = _read_build(cycle, logins)
        if cycle.get("_bind_build"):
            return actual
        if actual != cycle["build"]:
            raise Conflict("环境构建与本轮授权版本不一致，不能沿用本轮结论。请核对构建或发起新构建回归。")


def _wait_login(db, cycle, resume):
    """Preserve the frozen run. Reauthorizing a build check must never sign a report."""
    run_id = cycle["runs"][-1]["id"]
    message = "专用窗口已关闭、登录过期或访问受限，请登录被测系统并重新授权。"
    if resume == "queued":
        message += "已完成用例会保留，中断的用例将从头执行。"
        cycle_events.finish_open(db, cycle["id"], run_id, "activity.blocked", message)
    elif resume == "awaiting_signoff":
        message += "恢复后仍需人工重新签署。"
    cycle.update(status="waiting_login", login_resume=resume, login_message=message, _active=False)
    node = (new_id(), "controller", "统一认证")
    cycle_execution.event(db, cycle, *node, "activity.waiting", message)
    cycle["_login_node"] = node[0]
    store.record(cycle, message, run_id=run_id)


def _interrupt(db, cycle, message):
    if delegate_store.preparing(cycle):
        delegate_store.block(db, cycle, message, unknown=True)
        return
    run = cycle["runs"][-1]
    run.update(error=message, finished_at=store.now())
    if "_skills" in cycle:
        from . import controller_plan
        controller_plan.blocked(cycle, message)
        for task in run["plan"]["tasks"]:
            if task["status"] == "pending":
                task.update(status="skipped", reason="运行中断")
            if task["skill"] == "test-report":
                task.update(status="done", reason="仅汇总已取得的证据")
    run["report"] = cycle_quality.make_report(cycle, run)
    cycle.update(status="blocked", _active=False)
    store.record(cycle, message, run_id=run["id"])
    cycle_events.finish_open(db, cycle["id"], run["id"], "activity.unknown", message)
    store.save(db, cycle)


def recover(db):
    # A paused worker can still have a request in flight. Never replay it on startup.
    for row in db.execute("""SELECT data FROM test_cycles
                             WHERE status='running' OR (status='paused' AND json_extract(data,'$._active'))""").fetchall():
        cycle = json.loads(row[0])
        if delegate_store.preparing(cycle) and not cycle["_work"].get("in_flight"):
            cycle.update(_active=False, status="paused" if cycle["status"] == "paused" else "queued")
            store.save(db, cycle)
        else:
            _interrupt(db, cycle, "上次运行中断，部分请求结果未知。请先核实写入和计费情况，再手动重试。")


def _manual_event(db, cycle, action):
    run = cycle["runs"][-1]
    if action == "grant_writes" or (not run.get("started_at") and action != "reauth"):
        return
    if action in ("sign", "return"):
        node_id, role, label = run["gate_id"], "gate", "人工准出"
    elif action == "reauth":
        node_id, role, label = cycle.pop("_login_node"), "controller", "统一认证"
    elif action in ("file", "assign", "fixed"):
        node_id, role, label = new_id(), "defects", "缺陷跟踪"
    else:
        node_id, role, label = new_id(), "controller", "调度操作"
    text = cycle["history"][-1]["text"]
    cycle_execution.event(db, cycle, node_id, role, label, "activity.started", "已收到人工操作")
    if action == "sign":
        cycle_execution.event(db, cycle, node_id, role, label, "release.signed", text)
    if action in ("file", "assign", "fixed"):
        cycle_execution.event(db, cycle, node_id, role, label, "issue.updated", text)
    cycle_execution.event(db, cycle, node_id, role, label, "activity.completed", text)


class CycleService:
    def __init__(self, workspace):
        self.ws = workspace
        self.logins = cycle_login.LoginManager(lambda: browser_environment.preference(workspace)[0])
        self._paused_instances = {}
        self.stop = Event()
        self.wake = Event()
        self.worker = Thread(target=self._loop, name="personal-cycles", daemon=True)
        self.companion = Thread(target=self._loop, args=(True,), name="personal-batches", daemon=True)
        self.watcher = Thread(target=self._watch, name="personal-builds", daemon=True)

    def start(self):
        with self.ws.transaction(write=True) as db:
            recover(db)
        self.worker.start()
        self.companion.start()
        self.watcher.start()

    def close(self):
        self.stop.set()
        self.wake.set()
        self.logins.close()
        for thread in (self.worker, self.companion, self.watcher):
            thread.join(timeout=2)
        self._paused_instances.clear()

    def dispatch(self, project, command, key, identifier=None):
        digest = store.fingerprint(project, identifier, command)
        expired = False
        if identifier and command.action == "sign":
            with self.ws.transaction() as db:
                if prior := store.replay(db, key, digest):
                    return {"id": prior}
                cycle = store.get(db, project, identifier)
                store.check_action(db, cycle, command)
            try:
                check_build(cycle, self.logins)
            except cycle_login.LoginRequired:
                expired = True
        with self.ws.transaction(write=True) as db:
            if prior := store.replay(db, key, digest):
                return {"id": prior}
            if isinstance(command, cycle_batches.Batch):
                result = cycle_batches.create(db, project, command, key, digest, self.logins)
            elif identifier:
                cycle = store.get(db, project, identifier)
                if expired:
                    store.check_action(db, cycle, command)
                    _wait_login(db, cycle, "awaiting_signoff")
                else:
                    store.act(db, cycle, command, logins=self.logins)
                    if command.action == "resume" and cycle.get("_active"):
                        cycle["status"] = "running"
                    if (command.action in {"grant_writes", "authorize_origins"} and cycle.get("login_required")
                            and cycle["status"] == "queued" and not cycle.get("_active")):
                        # A stopped cycle can outlive its dedicated browser window.
                        # Rebind through the ordinary login gate before any billable replan.
                        try:
                            self.logins.require(project, cycle["origin"], cycle["_login_id"])
                        except cycle_login.LoginRequired:
                            _wait_login(db, cycle, "queued")
                    _manual_event(db, cycle, command.action)
            else:
                cycle = store.new(db, project, command, logins=self.logins)
            if not isinstance(command, cycle_batches.Batch):
                store.save(db, cycle)
                result = cycle["id"]
                db.execute("INSERT INTO cycle_receipts VALUES(?,?,?)", (key, digest, result))
        self.wake.set()
        return {"id": result}

    def _loop(self, companion=False):
        while not self.stop.is_set():
            try:
                if self.run_next(companion=companion):
                    continue
            except Exception:
                LOG.exception("Cycle scheduler failed")
            self.wake.wait(2)
            self.wake.clear()

    def _watch(self):
        while not self.stop.is_set():
            try:
                if self.poll_next():
                    continue
            except Exception:
                LOG.exception("Cycle build check failed")
            self.stop.wait(2)

    def poll_next(self):
        # Commit the next slot before loading the cycle. Even a failure to read
        # or save this watch must leave the other due cycles runnable.
        with self.ws.transaction(write=True) as db:
            now = time.time()
            row = db.execute("""SELECT id,revision FROM test_cycles WHERE status='waiting_fix' AND next_check<=?
                                ORDER BY next_check LIMIT 1""", (now,)).fetchone()
            if not row:
                return False
            db.execute("UPDATE test_cycles SET next_check=? WHERE id=?", (now + WATCH_SECONDS, row["id"]))
        try:
            self._poll_cycle(row["id"], row["revision"])
        except Exception:
            LOG.exception("Build check deferred for cycle %s", row["id"])
        return True

    def _poll_cycle(self, identifier, revision):
        with self.ws.transaction() as db:
            row = db.execute("""SELECT data FROM test_cycles WHERE id=? AND revision=?
                                AND status='waiting_fix'""", (identifier, revision)).fetchone()
            if not row or self.stop.is_set():
                return
            snapshot = json.loads(row[0])
            reason = store.stale(db, snapshot)
        build, message, expired = "", "", False
        if not reason:
            try:
                build = _read_build(snapshot, self.logins)
                message = f"当前构建 {build}，检测到新构建后将自动回归。"
            except cycle_login.LoginRequired:
                expired = True
            except Conflict as exc:
                message = str(exc)
            except Exception:
                LOG.exception("Build probe failed for cycle %s", identifier)
                message = f"检查构建时发生异常，将在 {WATCH_SECONDS} 秒后重试。"
        with self.ws.transaction(write=True) as db:
            cycle = store.get(db, snapshot["project_id"], snapshot["id"])
            if cycle["revision"] != snapshot["revision"] or self.stop.is_set():
                return
            if reason or (reason := store.stale(db, cycle)):
                _stop_watch(db, cycle, reason)
            elif expired:
                _wait_login(db, cycle, "waiting_fix")
                store.save(db, cycle)
            elif build and not any(r["build"] == build for r in cycle["runs"]):
                try:
                    store.queue(cycle, "regression", build, "检测到新构建，自动回归")
                except Conflict as exc:
                    _stop_watch(db, cycle, str(exc))
                else:
                    store.save(db, cycle)
                    self.wake.set()
            else:
                if message != cycle["watch_message"]:
                    cycle["watch_message"] = message
                    store.save(db, cycle, bump=False)
                db.execute("UPDATE test_cycles SET next_check=? WHERE id=?",
                           (time.time() + WATCH_SECONDS, cycle["id"]))

    def run_next(self, *, companion=False):
        with self.ws.transaction(write=True) as db:
            cycle = cycle_batches.next_ready(db, companion=companion)
            if not cycle:
                return False
            run = cycle["runs"][-1]
            cycle.update(status="running", _active=True, stale_reason=store.stale(db, cycle))
            run["started_at"] = run["started_at"] or store.now()
            cycle_execution.event(db, cycle, run["id"], "controller", "nasus", "activity.started",
                                  "开始执行 · " + run["build"])
            store.save(db, cycle)
        if cycle.get("batch_id"):
            self.wake.set()
        try:
            if delegate_store.preparing(cycle):
                from . import delegate_flow
                cycle = delegate_flow.advance(self, cycle)
                if cycle is None:
                    return True
            cycle_execution.execute(self, cycle, lambda current: check_build(current, self.logins))
        except cycle_login.LoginRequired:
            with self.ws.transaction(write=True) as db:
                current = store.get(db, cycle["project_id"], cycle["id"])
                if current.get("_active") and current["runs"][-1]["id"] == run["id"]:
                    _wait_login(db, current, "queued")
                    store.save(db, current)
        except Exception:
            LOG.exception("Cycle interrupted")
            with self.ws.transaction(write=True) as db:
                current = store.get(db, cycle["project_id"], cycle["id"])
                if current.get("_active") and current["runs"][-1]["id"] == run["id"]:
                    _interrupt(db, current, "执行中断，部分结果未知。请核实已发出的请求后再重试。")
        return True
