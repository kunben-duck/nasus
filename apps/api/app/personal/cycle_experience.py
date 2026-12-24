"""Project-local, verified lookup preferences. These never grant an action or identify an element."""
from __future__ import annotations

from hashlib import sha256
import re
import sqlite3

from .storage import encode


_CONTROLS = {"semantic", "attribute"}
_STRATEGIES = {
    "new": {"role", "label", "testid", "custom", "blank"},
    **dict.fromkeys(("composer", "submit", "agent", "option", "title", "reply"), _CONTROLS),
}


_HINT = re.compile(r"hint:[0-9a-f]{64}")
_ROUTE = re.compile(r"ui:(new|composer|submit|agent|option|click|fill|select|check|uncheck|inspect):[0-9a-f]{64}")


def _valid(kind, strategy):
    if not isinstance(kind, str) or not isinstance(strategy, str) or len(strategy) > 100:
        return False
    if strategy in _STRATEGIES.get(kind, ()):
        return True
    if _HINT.fullmatch(kind):
        return bool(re.fullmatch(r"[0-9a-f]{64}", strategy))
    match = _ROUTE.fullmatch(kind)
    if not match:
        return False
    path = strategy.split("/")
    goal = match[1]
    alternative = {"new": "ready", "submit": "enter"}.get(goal, goal)
    return (len(path) <= 7 and path[-1] in {goal, alternative}
            and all(move in {"expand", "hover", "dismiss"} for move in path[:-1]))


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
                                   if _valid(kind, strategy)}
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

    def route(self, goal, signature):
        path = self.preferred(f"ui:{goal}:{signature}")
        return path.split("/") if path else []

    def learn_route(self, goal, signature, moves):
        kind, path = f"ui:{goal}:{signature}", "/".join(moves)
        if _valid(kind, path):
            self._observed[kind] = path

    def suggested_target(self, signature, targets):
        """Resolve one matching fingerprint to a current, ephemeral control ID."""
        verified = self.preferred(f"hint:{signature}")
        ids = [code for code, digest in targets.items() if digest == verified]
        return ids[0] if len(ids) == 1 else ""

    def learn_target(self, signature, digest):
        kind = f"hint:{signature}"
        if _valid(kind, digest):
            self._observed[kind] = digest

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
