"""Field decisions in the node stream, separate from the model and execution state."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import json

_sink = ContextVar("model_field_diagnostic", default=None)
_LABELS = {"filtered": "已过滤", "retry": "自动纠错", "isolated": "已隔离",
           "blocked": "已拦截", "recovered": "纠错通过"}
_ITEM = "model.field"


@contextmanager
def bind(callback):
    """Bind only the worker which owns the response, including parallel planners."""
    token = _sink.set(callback)
    try:
        yield
    finally:
        _sink.reset(token)


def record(path, category, action, reason):
    if callback := _sink.get():
        callback(path, category, action, reason)


def write(service, cycle, ref, path, category, action, reason):
    """Inputs are host-created paths and fixed explanations, never raw model fields."""
    from . import cycle_execution
    label = _LABELS[action]
    payload = dict(id=_ITEM, path=path, category=category, action=action, reason=reason)
    with service.ws.transaction(write=True) as db:
        cycle_execution.event(db, cycle, *ref, "progress", f"{label} · {path} · {category} · {reason}", payload)


def history(db, cycle_id):
    # Events survive a stopped node and cannot be lost to another worker's checkpoint.
    rows = db.execute("""SELECT activity_id, role, label, detail FROM cycle_output
        WHERE task_id=? AND item_id=? AND kind='progress' AND item_id!='' ORDER BY seq""", (cycle_id, _ITEM))
    result = []
    for activity, role, label, detail in rows:
        item = json.loads(detail)
        result.append(dict(activity_id=activity, node=label, role=role, path=item["path"],
                           category=item["category"], action=item["action"], reason=item["reason"]))
    return result
