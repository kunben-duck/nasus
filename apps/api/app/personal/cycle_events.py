"""Read-only cycle monitoring. Producers write in the owning cycle transaction."""
from typing import Annotated

from fastapi import APIRouter, Query, Request
from fastapi.responses import StreamingResponse

from .agent_api import Cursor, _stream_output
from .storage import one

# Same wire format as task output, but a cycle has no conversation or task
# foreign key. A run (including each regression or retry) is its own turn.
SCHEMA = """
CREATE TABLE IF NOT EXISTS cycle_output (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL REFERENCES test_cycles(id) ON DELETE CASCADE,
    turn_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    activity_id TEXT NOT NULL,
    parent_activity_id TEXT,
    role TEXT NOT NULL,
    label TEXT NOT NULL,
    kind TEXT NOT NULL,
    text TEXT NOT NULL,
    item_id TEXT NOT NULL,
    detail TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);
CREATE INDEX IF NOT EXISTS cycle_output_cursor ON cycle_output(task_id, seq);
CREATE INDEX IF NOT EXISTS cycle_output_field_events ON cycle_output(task_id, item_id, seq)
    WHERE kind='progress' AND item_id!='';
CREATE INDEX IF NOT EXISTS cycle_output_activities ON cycle_output(task_id, run_id, activity_id)
    WHERE kind GLOB 'activity.*';
"""


def append(db, cycle_id, run_id, *, activity_id, parent_activity_id, role, label, kind,
           text="", item_id="", detail=""):
    return db.execute("""INSERT INTO cycle_output
        (task_id, turn_id, run_id, activity_id, parent_activity_id, role, label, kind, text, item_id, detail)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (cycle_id, run_id, run_id, activity_id, parent_activity_id, role, label, kind,
         text, item_id, detail)).lastrowid


def finish_open(db, cycle_id, run_id, kind, text):
    """Close interrupted nodes once, without revising completed evidence."""
    if kind not in ("activity.failed", "activity.stopped", "activity.unknown", "activity.blocked"):
        raise ValueError("Invalid interruption status")
    db.execute("""INSERT INTO cycle_output
        (task_id, turn_id, run_id, activity_id, parent_activity_id, role, label, kind, text, item_id, detail)
        SELECT task_id, turn_id, run_id, activity_id, parent_activity_id, role, label, ?, ?, '', ''
        FROM cycle_output
        WHERE seq IN (
            SELECT max(seq) FROM cycle_output
            WHERE task_id=? AND run_id=? AND kind GLOB 'activity.*' AND kind!='activity.dependencies'
            GROUP BY activity_id
        ) AND kind IN ('activity.started','activity.pending')
        ORDER BY seq DESC""", (kind, text, cycle_id, run_id))


def events(db, cycle_id, after=0, limit=200):
    return [dict(row) for row in db.execute("""SELECT * FROM cycle_output
        WHERE task_id=? AND seq>? ORDER BY seq LIMIT ?""", (cycle_id, after, limit))]


def _page(ws, identifier, after, limit=200):
    # A short read snapshot covers both status and events. Release the SQLite
    # connection before waiting on the client or the next heartbeat.
    with ws.transaction() as db:
        status = one(db, "SELECT status FROM test_cycles WHERE id=?", identifier)["status"]
        rows = events(db, identifier, after, limit)
    return rows, status not in ("queued", "running") and len(rows) < limit


def router(ws):
    api = APIRouter(prefix="/local/v1/cycles")

    @api.get("/{identifier}/output")
    def output(identifier: str, after: Cursor = 0, limit: Annotated[int, Query(ge=1, le=500)] = 200):
        return _page(ws, identifier, after, limit)[0]

    @api.get("/{identifier}/output/stream")
    def stream(identifier: str, request: Request, after: Cursor = 0, watch: bool = False):
        page = _page(ws, identifier, after)
        return StreamingResponse(_stream_output(ws, request, identifier, after, page, watch, load_page=_page),
                                 media_type="text/event-stream", headers={"X-Accel-Buffering": "no"})

    return api
