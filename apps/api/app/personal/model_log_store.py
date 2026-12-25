"""Isolated, expiring personal diagnostics. No request bodies in project backups."""
from __future__ import annotations

from contextlib import closing, contextmanager
import json
import logging
from pathlib import Path
import sqlite3
import threading
from time import time

MAX_ROWS = 10_000
MAX_BYTES = 256 * 1024 * 1024
_SCHEMA = """
CREATE TABLE IF NOT EXISTS preferences (
    id INTEGER PRIMARY KEY CHECK (id=1), detailed INTEGER NOT NULL, retention_days INTEGER NOT NULL
);
INSERT OR IGNORE INTO preferences VALUES (1,0,7);
CREATE TABLE IF NOT EXISTS calls (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL UNIQUE, started REAL NOT NULL,
    task_id TEXT NOT NULL, activity_id TEXT NOT NULL, project_id TEXT NOT NULL, trace_id TEXT NOT NULL,
    summary TEXT NOT NULL, size INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS expires ON calls(started);
CREATE INDEX IF NOT EXISTS tasks ON calls(task_id,activity_id,seq);
CREATE INDEX IF NOT EXISTS projects ON calls(project_id,seq);
CREATE INDEX IF NOT EXISTS traces ON calls(trace_id,seq);
CREATE TABLE IF NOT EXISTS bodies (
    id TEXT PRIMARY KEY REFERENCES calls(id) ON DELETE CASCADE, request TEXT, response TEXT, frames TEXT
);
"""
_INDEXED = {"task_id", "activity_id", "trace_id", "project_id"}
_FILTERS = _INDEXED | {"run_id", "turn_id", "source", "role", "status", "error_code", "model_id"}


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


class Store:
    def __init__(self, home: Path):
        self.path = home / "model-logs.sqlite3"
        self._active = {}
        self._lock = threading.Lock()
        # SQLite's busy timeout is for external lock holders. Queue this
        # workspace's short transactions locally, including competing readers
        # during a Windows journal flush. Never hold it for network I/O.
        self._db_lock = threading.Lock()
        self.ready = False
        try:
            self.path.touch(mode=0o600, exist_ok=True)
            with self._db() as db:
                db.executescript(_SCHEMA)
                self._prune(db)
                # The launcher holds the per-workspace lock. Never resume inference here.
                db.execute("""UPDATE calls SET summary=json_set(summary, '$.status','unknown',
                         '$.error_code','interrupted', '$.error','上次运行中断，未记录到最终结果。')
                         WHERE json_extract(summary,'$.status')='running'""")
            self.ready = True
        except (OSError, sqlite3.Error, ValueError):
            logging.warning("模型调用日志暂不可用，请检查数据目录或磁盘空间。")

    @contextmanager
    def _db(self, write=True):
        with self._db_lock, closing(sqlite3.connect(self.path, timeout=0.5)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA secure_delete=ON")
            db.execute("PRAGMA temp_store=MEMORY")
            with db:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield db

    @staticmethod
    def _settings(db):
        row = db.execute("SELECT * FROM preferences WHERE id=1").fetchone()
        return dict(detailed=bool(row["detailed"]), retention_days=row["retention_days"])

    def configure(self, *, detailed, retention_days):
        if type(detailed) is not bool or type(retention_days) is not int or not 1 <= retention_days <= 30:
            raise ValueError("无效的日志设置")
        with self._db() as db:
            db.execute("UPDATE preferences SET detailed=?,retention_days=? WHERE id=1", (detailed, retention_days))
            self._prune(db)
            return self._settings(db)

    def _prune(self, db):
        days = self._settings(db)["retention_days"]
        db.execute("DELETE FROM calls WHERE started<?", (time() - days * 86400,))
        db.execute("""DELETE FROM calls WHERE seq <=
                   (SELECT seq FROM calls ORDER BY seq DESC LIMIT 1 OFFSET ?)""", (MAX_ROWS,))
        used = db.execute("SELECT coalesce(sum(size),0) FROM calls").fetchone()[0]
        if used > MAX_BYTES:
            for row in db.execute("SELECT seq,size FROM calls ORDER BY seq"):
                used -= row["size"]
                if used <= MAX_BYTES:
                    db.execute("DELETE FROM calls WHERE seq<=?", (row["seq"],))
                    break

    def cleanup(self):
        if self.ready:
            try:
                with self._db() as db:
                    self._prune(db)
            except sqlite3.Error:
                logging.warning("模型调用日志清理暂未完成，将在下一轮重试。")

    def clear(self):
        with self._db() as db:
            return db.execute("DELETE FROM calls").rowcount

    def begin(self, call, body):
        # Do not hold the writer lock during potentially expensive redaction.
        with self._db(write=False) as db:
            enabled = self._settings(db)["detailed"]
        request = call.serialize(body) if enabled else None
        with self._db() as db:
            call.detailed = enabled and self._settings(db)["detailed"]
            if not call.detailed:
                request = None
            item = call.summary()
            db.execute("""INSERT INTO calls(id,started,task_id,activity_id,project_id,trace_id,summary,size)
                       VALUES(?,?,?,?,?,?,?,?)""",
                       (item["id"], time(), item["task_id"], item["activity_id"], item["project_id"],
                        item["trace_id"], encode(item), len(request.encode()) if request else 0))
            if request is not None:
                db.execute("INSERT INTO bodies(id,request) VALUES(?,?)", (item["id"], request))
            self._prune(db)
        with self._lock:
            self._active[call.id] = call

    def finish(self, call):
        try:
            data = call.bodies() if call.detailed else {}
            item = call.summary()
            with self._db() as db:
                # A cleared or expired in-flight call must never reappear.
                if not db.execute("UPDATE calls SET summary=?,size=size+? WHERE id=?",
                                  (encode(item), sum(len(s.encode()) for s in data.values()), call.id)).rowcount:
                    return
                if data:
                    db.execute("UPDATE bodies SET response=?,frames=? WHERE id=?",
                               (data["response"], data["frames"], call.id))
                    self._prune(db)
        finally:
            with self._lock:
                self._active.pop(call.id, None)

    def annotate(self, identifier, error):
        with self._db() as db:
            db.execute("""UPDATE calls SET summary=json_patch(summary, ?) WHERE id=?""", (encode(error), identifier))

    def _row(self, row, detail=False):
        item = json.loads(row["summary"])
        item["seq"] = row["seq"]
        active = None
        if item["status"] == "running":
            with self._lock:
                active = self._active.get(item["id"])
            if active is not None:
                item.update(active.summary())
        if detail:
            live = active.bodies(live=True) if active is not None and item["detailed"] else {}
            for key in ("request", "response", "frames"):
                encoded = live.get(key) or row[key]
                item[key] = json.loads(encoded) if encoded else ([] if key == "frames" else None)
        return item

    def detail(self, identifier):
        with self._db(write=False) as db:
            row = db.execute("""SELECT c.seq,c.id,c.summary,b.request,b.response,b.frames
                              FROM calls c LEFT JOIN bodies b ON c.id=b.id WHERE c.id=?""",
                             (identifier,)).fetchone()
        return self._row(row, True) if row else None

    def list(self, *, limit=40, before=None, model="", **filters):
        clauses, values = [], []
        for name, value in filters.items():
            if value and name in _FILTERS:
                column = name if name in _INDEXED else f"json_extract(summary,'$.{name}')"
                clauses.append(column + "=?")
                values.append(value)
        if model:
            clauses.append("""(instr(lower(json_extract(summary,'$.model')),lower(?)) OR
                             instr(lower(json_extract(summary,'$.served_model')),lower(?)))""")
            values.extend([model, model])
        if before is not None:
            clauses.append("seq<?")
            values.append(before)
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with self._db(write=False) as db:
            settings = self._settings(db)
            rows = db.execute("SELECT seq,id,summary FROM calls" + where + " ORDER BY seq DESC LIMIT ?",
                              (*values, limit + 1)).fetchall()
        return dict(settings=settings, items=[self._row(r) for r in rows[:limit]],
                    next=rows[limit - 1]["seq"] if len(rows) > limit else None)
