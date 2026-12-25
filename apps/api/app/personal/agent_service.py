"""In-process task workers. A single launcher owns the workspace lock."""
from __future__ import annotations

import logging
from threading import Event, Lock, Thread

from . import agent_store as store, model_logs, node_output, node_store, provider
from .agent_budget import charge, check_current
from .agent_signals import AgentPause
from .storage import new_id, one

UNKNOWN = "上次模型请求的结果未知，可能已计费。未自动重发，请确认后重试。"


def recover(db):
    # Only the desktop process holding the workspace lock can run this reconciliation.
    db.execute("UPDATE agent_calls SET state='unknown' WHERE state='reserved'")
    pending = db.execute("""SELECT id,status,attempt FROM agent_tasks
                            WHERE status IN ('running','stopped','budget')""").fetchall()
    for task in pending:
        if db.execute("SELECT 1 FROM agent_calls WHERE attempt=? AND state='unknown'",
                      (task["attempt"],)).fetchone():
            node_store.finish_open(db, task["id"], task["attempt"], "activity.unknown", UNKNOWN)
            store.state(db, task["id"], "unknown", UNKNOWN)
            store.event(db, task["id"], "unknown", UNKNOWN)
        elif task["status"] == "budget":
            # Do not spend on a previously paused turn until its owner resumes it.
            store.state(db, task["id"], "stopped")
            store.event(db, task["id"], "stopped", "旧任务已解除用量限制，可继续上一轮。")
        elif task["status"] == "running":
            node_store.finish_open(db, task["id"], task["attempt"], "activity.stopped", "上次运行中断")
            store.state(db, task["id"], "queued")
            store.event(db, task["id"], "queued", "正在从本地检查点继续")


def load_model(db, identifier):
    return provider.ModelConfig(**dict(one(db, "SELECT name,model,url FROM models WHERE id=?", identifier)))


class AgentService:
    def __init__(self, workspace):
        self.ws = workspace
        self.stop = Event()
        self.wake = Event()
        self.lock = Lock()
        self.busy = set()
        self.workers = [Thread(target=self._worker, daemon=True, name=f"personal-agent-{i}") for i in range(2)]

    def start(self):
        with self.ws.transaction(write=True) as db:
            recover(db)
        for worker in self.workers:
            worker.start()

    def close(self):
        self.stop.set()
        self.wake.set()
        for worker in self.workers:
            worker.join(timeout=2)

    def probe(self, identifier):
        with self.ws.transaction() as db:
            model = load_model(db, identifier)
        from .agent_model import probe
        with model_logs.bind(self.ws, source="probe", model_id=identifier, role="tester", label="测试工具调用"):
            result = probe(model, self.ws.model_keys.get(identifier))
            if not result["tools"]:
                model_logs.failure("tool_probe", result["message"])
        with self.ws.transaction(write=True) as db:
            db.execute("""INSERT INTO agent_capabilities(model_id,tools,message) VALUES(?,?,?)
                       ON CONFLICT(model_id) DO UPDATE SET tools=excluded.tools,
                       message=excluded.message,checked_at=CURRENT_TIMESTAMP""",
                       (identifier, result["tools"], result["message"]))
        return result

    def dispatch(self, key, command, task_id=None, project=None):
        with self.ws.transaction(write=True) as db:
            result = store.dispatch(db, key, command, task_id, project)
        self.wake.set()
        return result

    def _worker(self):
        while not self.stop.is_set():
            self.wake.clear()
            try:
                if self.process_next():
                    continue
            except Exception:
                logging.error("nasus 本地存储异常，请检查磁盘并重启。")
            self.wake.wait(3)

    def process_next(self):
        # A stopped call may still be returning. Never run two graphs on one thread_id.
        with self.lock:
            with self.ws.transaction(write=True) as db:
                queue = db.execute("SELECT * FROM agent_tasks WHERE status='queued' ORDER BY updated_at,rowid")
                task = next((dict(row) for row in queue if row["id"] not in self.busy), None)
                if not task:
                    return False
                tid = task["id"]
                task["attempt"] = new_id()
                db.execute("UPDATE agent_tasks SET attempt=? WHERE id=?", (task["attempt"], tid))
                store.state(db, tid, "running")
                store.event(db, tid, "running", "开始处理当前轮次")
                node_store.append(db, task, activity_id=task["attempt"], parent_activity_id=None,
                                  role="controller", label="nasus", kind="activity.started", text="开始处理当前轮次")
            self.busy.add(tid)
        try:
            try:
                answer = self._turn(task)
                self._complete(task, "ready", answer=answer)
            except AgentPause as exc:
                self._complete(task, exc.status, str(exc))
            except provider.ModelError as exc:
                self._complete(task, "unknown" if exc.unknown else "failed", str(exc))
            except Exception:
                self._complete(task, "failed", "nasus 处理失败，已保留任务记录。请检查本地环境和模型配置。")
            return True
        finally:
            with self.lock:
                self.busy.discard(tid)
            self.wake.set()

    def _turn(self, task):
        from .agent_delivery import Delivery
        from .agent_runtime import run_turn
        from .agent_tools import make_tools

        def record(**fields):
            with self.ws.transaction(write=True) as db:
                check_current(db, task)
                node_store.append(db, task, **fields)

        def log_model(activity_id, label, role):
            return model_logs.bind(self.ws, source="chat", project_id=task["project_id"], task_id=task["id"],
                                   turn_id=task["turn_id"], run_id=task["attempt"], role=role,
                                   model_id=task[role], activity_id=activity_id, label=label)

        recorder = node_output.Recorder(task["attempt"], record, log_model=log_model)

        def emit(kind, text):
            with self.ws.transaction(write=True) as db:
                check_current(db, task)
                if self.stop.is_set():
                    raise AgentPause("queued", "应用退出，等待下次启动后继续。")
                store.event(db, task["id"], kind, text)
            if kind != "tool":  # Tool nodes already have structured start and result records.
                node_output.publish("progress", text)

        def on_root(root_id):
            with self.ws.transaction(write=True) as db:
                check_current(db, task)
                if not db.execute("SELECT 1 FROM code_roots WHERE id=? AND project_id=? AND active=1",
                                  (root_id, task["project_id"])).fetchone():
                    raise AgentPause("failed", "目录已撤销或不属于本项目。")
                db.execute("INSERT OR IGNORE INTO agent_sources VALUES(?,?)", (task["id"], root_id))

        with self.ws.transaction() as db:
            check_current(db, task)
            prompt = one(db, """SELECT content FROM agent_messages WHERE id=? AND task_id=? AND role='user'""",
                         task["turn_id"], task["id"])["content"]
            models = {role: load_model(db, task[role]) for role in store.ROLES}
        def meter(role, body):
            if self.stop.is_set():
                raise AgentPause("queued", "应用退出，等待下次启动后继续。")
            return charge(self.ws, task, role, body)

        def resolve_key(role):
            reference = task[role]
            if not self.ws.model_keys.loaded(reference):
                emit("credentials", "正在读取模型凭据。如果系统弹出授权提示，请在本机确认。")
            key = self.ws.model_keys.get(reference)
            recorder.protect(key)
            return key

        with recorder.bind():
            business = Delivery(self.ws, task, prompt, models["generator"], meter, emit, on_root, resolve_key)
            answer = run_turn(task_id=task["id"], turn_id=task["turn_id"], prompt=business.user_prompt(),
                              checkpoint_path=self.ws.path.with_name("agent-checkpoints.sqlite3"),
                              models=models, resolve_key=resolve_key,
                              tools=make_tools(self.ws, task["project_id"], on_root),
                              meter=meter, emit=emit, business=business)
            return recorder.safe(business.response(answer))

    def _complete(self, task, status, error=None, answer=None):
        tid = task["id"]
        with self.ws.transaction(write=True) as db:
            current = one(db, "SELECT * FROM agent_tasks WHERE id=?", tid)
            if current["attempt"] != task["attempt"] or current["turn_id"] != task["turn_id"]:
                return
            unsettled = db.execute("SELECT 1 FROM agent_calls WHERE attempt=? AND state!='settled'",
                                   (task["attempt"],)).fetchone()
            if current["status"] == "stopped" and not unsettled:
                return
            if unsettled:
                # Keep the safe reason from this call. A crash or interruption has no such detail.
                if status != "unknown" or not error:
                    status, error = "unknown", UNKNOWN
            elif current["status"] != "running":
                return
            if status == "ready":
                check_current(db, task)
                db.execute("""INSERT INTO agent_messages(id,task_id,turn_id,role,content)
                              VALUES(?,?,?,'assistant',?)""", (new_id(), tid, task["turn_id"], answer))
                db.execute("UPDATE agent_calls SET response=NULL WHERE task_id=? AND turn_id=?",
                           (tid, task["turn_id"]))
                node_store.append(db, task, activity_id=task["attempt"], parent_activity_id=None,
                                  role="controller", label="nasus", kind="activity.completed", text="本轮已完成")
            else:
                kind, hint = {
                    "unknown": ("activity.unknown", UNKNOWN),
                    "queued": ("activity.stopped", "运行已中断，下次启动时继续"),
                    "stopped": ("activity.stopped", "已停止"),
                }.get(status, ("activity.failed", "本轮未完成，请检查任务提示"))
                node_store.finish_open(db, tid, task["attempt"], kind, hint)
            store.state(db, tid, status, error)
            store.event(db, tid, status, error or "本轮已完成，可继续追问")
