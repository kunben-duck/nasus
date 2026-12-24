"""Project-local, verified lookup preferences. These never grant an action or identify an element."""
from __future__ import annotations

from hashlib import sha256
import sqlite3

from .storage import encode


_CONTROLS = {"semantic", "attribute"}
_STRATEGIES = {
    "new": {"role", "label", "testid", "custom", "blank"},
    **dict.fromkeys(("composer", "submit", "agent", "option", "title", "reply"), _CONTROLS),
}


class Experience:
    """One case owns its observations. Parallel cases only share committed SQLite rows."""

    def __init__(self):
        self._verified = {}
        self._observed = {}
        self._key = None

    @classmethod
    def load(cls, ws, cycle):
        value = cls()
        if "delegation" in cycle and not cycle.get("_template"):
            # The user declined project defaults for this delegation.
            return value
        target = encode([cycle["origin"], cycle["entry_path"], cycle["environment"]])
        key = (cycle["project_id"], sha256(target.encode()).hexdigest())
        try:
            with ws.transaction() as db:
                rows = db.execute("SELECT kind, strategy FROM ui_experience WHERE project_id=? AND target=?", key)
                value._verified = {kind: strategy for kind, strategy in rows
                                   if strategy in _STRATEGIES.get(kind, ())}
        except sqlite3.Error:
            # A missing or unreadable preference must not interrupt an approved task.
            return value
        value._key = key
        return value

    def preferred(self, kind):
        return self._verified.get(kind, "")

    def remember(self, kind, strategy):
        if strategy in _STRATEGIES.get(kind, ()):
            self._observed[kind] = strategy

    def save(self, ws):
        if not self._key or not self._observed:
            return
        # Update only observed controls. A concurrent case may have learned
        # another control since load(), even on the very same page.
        try:
            with ws.transaction(write=True) as db:
                db.executemany("""INSERT INTO ui_experience(project_id,target,kind,strategy) VALUES(?,?,?,?)
                    ON CONFLICT(project_id,target,kind) DO UPDATE SET strategy=excluded.strategy""",
                               [(*self._key, kind, strategy) for kind, strategy in self._observed.items()])
        except sqlite3.Error:
            # The case result was already committed separately and remains authoritative.
            pass
