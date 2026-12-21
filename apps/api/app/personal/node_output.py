"""Task-local output for the personal graph. No credentials or callbacks in graph state."""
from __future__ import annotations

import re
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from threading import Lock
from time import monotonic
from uuid import uuid4

from .agent_signals import AgentPause


@dataclass(frozen=True)
class _Node:
    recorder: Recorder
    identifier: str
    parent: str | None
    role: str
    label: str

    def send(self, kind, text="", item_id="", detail=""):
        self.recorder.sink(activity_id=self.identifier, parent_activity_id=self.parent,
                           role=self.role, label=self.label, kind=kind, text=text,
                           item_id=item_id, detail=detail)


# LangGraph copies the calling context into each executor. Siblings share a
# recorder but never the current node or the active model message.
_node: ContextVar[_Node | None] = ContextVar("personal_output_node", default=None)
_message: ContextVar[_Message | _Structured | None] = ContextVar("personal_output_message", default=None)
_HIDDEN = re.compile(r"<(/?)(think(?:ing)?|reasoning|analysis)\b[^>]*>", re.I)
_CREDENTIAL = re.compile(
    r"""(?:api[_ -]?key|secret|token|password|authorization|密钥|密码)["']?\s*[:=：]|"""
    r"bearer\s+|(?<![a-z0-9])(?:sk-|ghp_|github_pat_)|-----BEGIN [^\n]*PRIVATE KEY", re.I)


def _visible(text, partial):
    parts, depth, offset = [], 0, 0
    for tag in _HIDDEN.finditer(text):
        if not depth:
            parts.append(text[offset:tag.start()])
        depth = max(0, depth - 1) if tag[1] else depth + 1
        offset = tag.end()
    if not depth:
        tail = text[offset:]
        # An opening tag can span any number of transport chunks.
        if partial and tail.rfind("<") > tail.rfind(">"):
            tail = tail[:tail.rfind("<")]
        parts.append(tail)
    return "".join(parts)


class Recorder:
    def __init__(self, root_id, sink):
        self.root_id = root_id
        self.sink = sink
        self.lock = Lock()
        self.keys = set()
        self.analysts = 0

    @contextmanager
    def bind(self):
        token = _node.set(_Node(self, self.root_id, None, "controller", "nasus"))
        try:
            yield
        finally:
            _node.reset(token)

    def protect(self, key):
        if key:
            with self.lock:
                self.keys.add(key)

    def safe(self, text, *, partial=False):
        if not text:
            return ""
        text = _visible(text, partial)
        with self.lock:
            keys = sorted(self.keys, key=len, reverse=True)
        for key in keys:
            text = text.replace(key, "[已隐藏]")
            # Do not persist a key prefix at the end of an incomplete response.
            if partial:
                for n in range(min(len(key) - 1, len(text)), 0, -1):
                    if text.endswith(key[:n]):
                        text = text[:-n]
                        break
        # Once a credential starts, withhold its value through the end of line.
        return "\n".join(_hide_line(line) for line in text.split("\n"))


def _hide_line(line):
    match = _CREDENTIAL.search(line)
    return line[:match.start()] + "[已隐藏]" if match else line


def publish(kind, text="", *, detail=""):
    node = _node.get()
    if node:
        safe = node.recorder.safe
        node.send(kind, safe(text), detail=safe(detail)[:1500])


@dataclass
class _Outcome:
    kind: str = "activity.completed"
    text: str = "已完成"

    def waiting(self, text):
        self.kind, self.text = "activity.waiting", text

    def failed(self, text):
        self.kind, self.text = "activity.failed", text


@contextmanager
def activity(role, label):
    outcome = _Outcome()
    parent = _node.get()
    if parent is None:
        yield outcome
        return
    recorder = parent.recorder
    if role == "analyst" and label == "只读分析":
        with recorder.lock:
            recorder.analysts += 1
            label = f"{label} {recorder.analysts}"
    child = _Node(recorder, uuid4().hex, parent.identifier, role, label)
    child.send("activity.started", label)
    token = _node.set(child)
    try:
        yield outcome
    except Exception as exc:
        if getattr(exc, "unknown", False) or getattr(exc, "status", "") == "unknown":
            child.send("activity.unknown", "请求结果未知，未自动重发")
        elif isinstance(exc, AgentPause) and exc.status in ("queued", "stopped"):
            child.send("activity.stopped", "执行中断")
        else:
            child.send("activity.failed", "节点未完成，请检查任务提示")
        raise
    else:
        child.send(outcome.kind, recorder.safe(outcome.text))
    finally:
        _node.reset(token)


class _Message:
    def __init__(self, node):
        self.node = node
        self.identifier = uuid4().hex
        self.parts = []
        self.last = 0.0
        self.sent = ""

    def add(self, text):
        self.parts.append(text)
        now = monotonic()
        if now - self.last < 0.1:
            return
        self.last = now
        visible = self.node.recorder.safe("".join(self.parts), partial=True)
        if visible.startswith(self.sent) and len(visible) > len(self.sent):
            self.node.send("output.delta", visible[len(self.sent):], self.identifier)
            self.sent = visible

    def complete(self, text):
        # The policy-approved reply replaces all provisional chunks for this item.
        visible = self.node.recorder.safe(text)
        if visible or self.sent:
            self.node.send("output.completed", visible or "（本次调用未返回正文）", self.identifier)


@contextmanager
def message():
    node = _node.get()
    if node is None:
        yield None
        return
    current = _Message(node)
    token = _message.set(current)
    try:
        yield current
    finally:
        _message.reset(token)


class _Structured:
    """Report transport progress only. JSON becomes an artifact after validation."""

    def __init__(self):
        self.size = 0
        self.last = 0.0

    def add(self, text):
        self.size += len(text)
        now = monotonic()
        if now - self.last >= 1:
            publish("progress", f"已接收 {self.size} 个字符，完整接收后校验")
            self.last = now


@contextmanager
def structured():
    token = _message.set(_Structured() if _node.get() else None)
    try:
        yield
    finally:
        _message.reset(token)


def wants_stream(*, structured=False):
    return isinstance(_message.get(), _Structured if structured else _Message)


def delta(text):
    current = _message.get()
    if current and text:
        current.add(text)
