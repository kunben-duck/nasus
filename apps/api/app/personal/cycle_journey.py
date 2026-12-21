"""Cycle-scoped exploration evidence. A route is a hint, never a business assertion."""
from __future__ import annotations

from . import cycle_events, cycle_store as store, cycle_ui, node_output
from .storage import new_id

_TASKS = {
    "observe": ("analyst", "页面感知"),
    "plan": ("generator", "测试路径规划"),
    "vision": ("analyst", "布局辅助选路"),
    "verify": ("reviewer", "业务结果验证"),
    "recover": ("analyst", "路径调整"),
}
_GROUP = {"match": "observe", "navigate": "plan", "stop": "recover"}


def _text(value, limit=180):
    return node_output.Recorder("", None).safe(" ".join(value.split()))[:limit]


def route_memory(cycle, case_id):
    for old in reversed(cycle["runs"][:-1]):
        for result in old["results"]:
            if (result["case_id"] == case_id and result["status"] == "passed"
                    and old.get("report") and not old.get("error")):
                return result.get("route", [])
    return []


class Journey:
    def __init__(self, ws, cycle, case, parent):
        self.ws, self.cycle, self.parent = ws, cycle, parent
        self.case_id, self.number = case["case_id"], case["number"]
        self.run_id = cycle["runs"][-1]["id"]
        self.nodes = {}
        self.records = []
        self.step = 1
        self.target = "被测入口"
        self.memory = route_memory(cycle, self.case_id)

    def focus(self, step, index):
        self.step = index
        # No URLs, values or page text. Keep identifiers scoped to their case.
        self.target = _text(" ".join([cycle_ui.LABELS[step.action], step.selector]), 64)

    def _current(self, db):
        current = store.get(db, self.cycle["project_id"], self.cycle["id"])
        if (current["runs"][-1]["id"] != self.run_id or current["status"] not in ("running", "paused")
                or not current.get("_active") or not current.get("browser_authorized")
                or not current.get("explore") or store.stale(db, current)):
            from .cycle_ui_runner import _Unavailable
            raise _Unavailable("测试依据或授权已变化，已停止本次操作。")
        return current

    def check(self):
        with self.ws.transaction() as db:
            self._current(db)

    def reserve_visual(self):
        # Reserve before any billable I/O. A login interruption does not renew
        # this budget on the same run, even if the next page layout differs.
        if not self.cycle.get("visual_assist"):
            return False
        with self.ws.transaction(write=True) as db:
            current = self._current(db)
            run = current["runs"][-1]
            used = run.setdefault("visual_attempts", [])
            if not current.get("visual_assist") or self.case_id in used:
                return False
            used.append(self.case_id)
            store.save(db, current, bump=False)
        return True

    def _append(self, db, group, kind, text, payload=None):
        role, label = _TASKS[group]
        cycle_events.append(db, self.cycle["id"], self.run_id, activity_id=self.nodes[group],
                            parent_activity_id=self.parent, role=role, label=label + " · " + self.number,
                            kind=kind, text=text, detail=node_output.safe_json(payload) if payload else "")

    def send(self, phase, text, *, label="", count=None):
        group = _GROUP.get(phase, phase)
        row = dict(step=self.step, phase=phase, target=self.target, label=_text(label, 64), text=_text(text))
        if count is not None:
            row["count"] = count
        with self.ws.transaction(write=True) as db:
            if group not in self.nodes:
                self.nodes[group] = new_id()
                self._append(db, group, "activity.started", _TASKS[group][1])
            self._append(db, group, "browser.explore", row["text"],
                         dict(id=self.parent, case_id=self.case_id, **row))
        self.records.append(row)

    def finish(self, db, result, route):
        for group in self.nodes:
            kind = "completed"
            if result["status"] == "unverified":
                kind = "blocked"
            elif group == "verify" and result["status"] == "failed":
                kind = "failed"
            last = next(row for row in reversed(self.records) if _GROUP.get(row["phase"], row["phase"]) == group)
            self._append(db, group, "activity." + kind, last["text"])
        result.update(exploration=self.records, route=[_text(name, 48) for name in route])
