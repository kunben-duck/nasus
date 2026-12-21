"""Append-only output for personal task runs. Callers own the transaction."""
SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS agent_output (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL REFERENCES agent_tasks(id) ON DELETE CASCADE,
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
CREATE INDEX IF NOT EXISTS agent_output_cursor ON agent_output(task_id, seq);
CREATE INDEX IF NOT EXISTS agent_output_activities ON agent_output(task_id, run_id, activity_id)
    WHERE kind GLOB 'activity.*';
PRAGMA user_version=7;
COMMIT;
"""


def append(db, task, *, activity_id, parent_activity_id, role, label, kind, text="", item_id="", detail=""):
    return db.execute("""INSERT INTO agent_output
        (task_id, turn_id, run_id, activity_id, parent_activity_id, role, label, kind, text, item_id, detail)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (task["id"], task["turn_id"], task["attempt"], activity_id, parent_activity_id, role,
         label, kind, text, item_id, detail)).lastrowid


def finish_open(db, task_id, run_id, kind, text):
    """Close children first. Replaying recovery must not overwrite finished activities."""
    if kind not in ("activity.failed", "activity.unknown", "activity.stopped"):
        raise ValueError("Invalid interruption status")
    db.execute("""INSERT INTO agent_output
        (task_id, turn_id, run_id, activity_id, parent_activity_id, role, label, kind, text, item_id, detail)
        SELECT task_id, turn_id, run_id, activity_id, parent_activity_id, role, label, ?, ?, '', ''
        FROM agent_output
        WHERE seq IN (
            SELECT max(seq) FROM agent_output
            WHERE task_id=? AND run_id=? AND kind GLOB 'activity.*' AND kind!='activity.dependencies'
            GROUP BY activity_id
        ) AND kind IN ('activity.started','activity.pending')
        ORDER BY seq DESC""", (kind, text, task_id, run_id))


def events(db, task_id, after=0, limit=200):
    return [dict(row) for row in db.execute("""SELECT * FROM agent_output
        WHERE task_id=? AND seq>? ORDER BY seq LIMIT ?""", (task_id, after, limit))]
