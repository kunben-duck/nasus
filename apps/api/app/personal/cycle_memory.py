"""Local, disposable hints for ranking newly observed menus. Never replay browser actions."""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from time import time

from .storage import Conflict, encode, one

# This cache may be dropped independently of any workspace version or report.
# A small reset barrier prevents an in-flight run from undoing a user's clear.
SCHEMA = """
CREATE TABLE IF NOT EXISTS browser_memory (
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    target TEXT NOT NULL, controls TEXT NOT NULL, recorded INTEGER NOT NULL,
    PRIMARY KEY(project_id, target)
);
CREATE TABLE IF NOT EXISTS browser_memory_reset (
    project_id TEXT PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
    through_seq INTEGER NOT NULL
);
"""
MAX_TARGETS = 128
TTL = 30 * 86400
_ROLES = {"textbox", "select", "combobox", "checkbox", "radio", "button", "link", "tab", "menuitem", "summary"}
_TOKEN = re.compile(r"#[a-f0-9]{64}")


def _digest(value):
    return "#" + hashlib.sha256(value.encode("utf-8", "replace")).hexdigest()


def _scope(cycle, case):
    # No input/expected values, credentials or account identifiers in this key.
    # Exclude build and mutable case IDs so another run can use the same flow.
    shape = [[s["action"], s.get("selector", ""), s.get("path", "")] for s in case["steps"]]
    return _digest(encode([cycle["origin"], cycle["entry_path"], bool(cycle.get("login_required")),
                           bool(cycle.get("allow_writes")), case["point"], shape]))


def _token(name):
    from .cycle_navigation import _norm
    return _digest(_norm(name))


def matches(hints, prefix):
    """A prefix preference only. The navigator independently checks the actual menu first."""
    return len(hints) >= len(prefix) and all(
        hint == (_token(name) if _TOKEN.fullmatch(hint) else name)
        for hint, name in zip(hints, prefix))


def structure(scene, control):
    """Associate a step with its anonymous page structure and active region.

    Two controls from the same rendering share the same structure, independent
    of DOM order, visible text, business values and screen coordinates.
    """
    shape = sorted((c.role, c.region, c.nav, c.disclosure) for c in scene.controls)
    return [_digest(encode(shape)), control.region]


def observation(route, role):
    # Only menu fingerprints and the matched role survive. No DOM, field values,
    # text, links, coordinates, page IDs, screenshots or executable operations.
    if role in _ROLES and len(route) <= 5 and all(isinstance(name, str) and 0 < len(name) <= 64 for name in route):
        return [role, [_token(name) for name in route]]


def _valid(items):
    if not isinstance(items, dict) or not 1 <= len(items) <= 48:
        return False
    for key, item in items.items():
        if not (isinstance(key, str) and key.isdecimal() and 1 <= int(key) <= 48
                and isinstance(item, list) and len(item) in (2, 3) and isinstance(item[0], str)
                and item[0] in _ROLES and isinstance(item[1], list) and len(item[1]) <= 5
                and all(isinstance(s, str) and _TOKEN.fullmatch(s) for s in item[1])):
            return False
        if len(item) == 3:
            page = item[2]
            if not (isinstance(page, list) and len(page) == 2 and isinstance(page[0], str)
                    and _TOKEN.fullmatch(page[0]) and page[1] in ("", "dialog", "row", "area")):
                return False
    return True


def recall(db, cycle, case):
    if not cycle.get("explore") or not cycle.get("browser_authorized"):
        return {}
    try:
        row = db.execute("""SELECT controls FROM browser_memory
            WHERE project_id=? AND target=? AND recorded>? AND length(controls)<=24000""",
            (cycle["project_id"], _scope(cycle, case), int(time()) - TTL)).fetchone()
        if row:
            items = json.loads(row[0])
            if _valid(items):
                return {int(k): v for k, v in items.items()}
    except (sqlite3.Error, ValueError, RecursionError, TypeError):
        pass  # A missing or unreadable hint must not prevent a fresh observation.
    return {}


def _publish(db, cycle, run, observations):
    project = cycle["project_id"]
    barrier = db.execute("SELECT through_seq FROM browser_memory_reset WHERE project_id=?", (project,)).fetchone()
    if barrier and db.execute("""SELECT 1 FROM cycle_output WHERE task_id=? AND run_id=? AND seq<=? LIMIT 1""",
                              (cycle["id"], run["id"], barrier[0])).fetchone():
        return
    now = int(time())
    candidates, failed = {}, set()
    for case in cycle["cases"]:
        if not case.get("auto_ui") or not case["steps"]:
            continue
        target = _scope(cycle, case)
        status, items = observations.get(case["case_id"], ("unverified", None))
        if status != "passed":
            failed.add(target)
        elif run["report"]["eligible"] and _valid(items):
            candidates[target] = encode(items)
    # If multiple cases share a goal, a single failure beats a previous success.
    db.executemany("DELETE FROM browser_memory WHERE project_id=? AND target=?",
                   [(project, target) for target in failed])
    db.executemany("""INSERT OR REPLACE INTO browser_memory(project_id,target,controls,recorded)
                      VALUES(?,?,?,?)""",
                   [(project, k, v, now) for k, v in candidates.items() if k not in failed])
    db.execute("DELETE FROM browser_memory WHERE project_id=? AND recorded<=?", (project, now - TTL))
    db.execute("""DELETE FROM browser_memory WHERE rowid IN
               (SELECT rowid FROM browser_memory WHERE project_id=?
                ORDER BY recorded DESC, rowid DESC LIMIT -1 OFFSET ?)""", (project, MAX_TARGETS))


def publish(db, cycle, run):
    """Called once while the finalized report and execution evidence are committed."""
    if not cycle.get("explore"):
        return
    observations = {r["case_id"]: (r["status"], r.pop("_observations", None)) for r in run["results"]}
    if not (cycle.get("browser_authorized") and run.get("report") and run.get("finished_at")
            and not cycle.get("stale_reason") and not run.get("error")):
        return
    db.execute("SAVEPOINT publish_memory")
    try:
        _publish(db, cycle, run, observations)
    except (sqlite3.Error, ValueError, RecursionError, TypeError):
        db.execute("ROLLBACK TO publish_memory")
    finally:
        db.execute("RELEASE publish_memory")


def stats(db, project):
    one(db, "SELECT id FROM projects WHERE id=?", project)
    count = db.execute("SELECT count(*) FROM browser_memory WHERE project_id=? AND recorded>?",
                       (project, int(time()) - TTL)).fetchone()[0]
    return {"count": count}


def clear(db, project, key):
    one(db, "SELECT id FROM projects WHERE id=?", project)
    digest = _digest(encode(["clear-browser-memory", project]))
    receipt = db.execute("SELECT fingerprint FROM commands WHERE id=?", (key,)).fetchone()
    if receipt:
        if receipt[0] != digest:
            raise Conflict("请求标识已用于其他操作，请刷新。")
        return stats(db, project)
    db.execute("DELETE FROM browser_memory WHERE project_id=?", (project,))
    db.execute("""INSERT OR REPLACE INTO browser_memory_reset
               SELECT ?, coalesce(max(seq),0) FROM cycle_output""", (project,))
    db.execute("INSERT INTO commands VALUES(?,?,?)", (key, digest, encode({"count": 0})))
    return {"count": 0}
