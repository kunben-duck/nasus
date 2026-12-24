"""Plan disposable conversation resources from frozen rules, never from model metadata.

An AC number is a logical slot, not a server identifier. The browser must prove
the actual resource is new, or can be selected again, before touching it.
"""
from __future__ import annotations

from collections import defaultdict, deque
from graphlib import CycleError, TopologicalSorter
import re

from . import cycle_business, cycle_intent
from .storage import Conflict

_EXISTING = re.compile(r"已有会话|现有会话|会话已存在|原会话标题|原有会话标题")
_EMPTY = re.compile(r"会话不存在|没有会话|无会话|自动新建")
_CHAT = re.compile(r"会话|对话|聊天|提问|消息|回复")
_FORBIDDEN = re.compile(
    r"(?:禁止|不得|不可|不允许|不要|请勿|不能|无需|严禁).{0,14}(?:新建|创建|新增|发送|提问|写入)|"
    r"(?:只允许|仅使用|只能使用|必须使用).{0,8}(?:现有|当前|原有|指定|已有)(?:会话|对话)|"
    r"\b(?:do not|never|must not)\s+(?:create|send|write)\b", re.I)
_LABEL = {"existing": "新建并准备已有会话", "fresh": "新建独立会话", "continue": "续用前置测试会话"}
_LOCAL_BAN = re.compile(r"\s*(AC-\d{3,})\s*[:：]?\s*(?:禁止|不得|不可|不允许|不要|请勿|不能|无需|严禁)"
                        r"(?:新建|创建|新增)(?:测试)?(?:会话|对话|聊天)[。.]?\s*", re.I)


def enabled(cycle):
    return all(cycle.get(field) is True for field in
               ("authorized", "browser_authorized", "allow_writes", "prepare_sessions"))


def _plain(text):
    return cycle_intent._QUOTE.sub("□", text)


def conversation(rule, steps):
    """Only literal, typed dialogue actions qualify. Do not reinterpret generic file forms."""
    actions = {step["action"] for step in steps}
    return "send" in actions or ("upload" in actions and bool(_CHAT.search(_plain(rule))))


def _mode(rule, steps):
    plain = _plain(rule)
    if _EMPTY.search(plain) or any(s["action"] == "capture" and s["value"] == "empty" for s in steps):
        return "fresh"
    if _EXISTING.search(plain) or any(s["action"] == "expect_unchanged" for s in steps):
        return "existing"
    return "fresh"


def _independent(d, identity, rule, steps):
    env = dict(instance=identity, mode=_mode(rule, steps))
    if any(step["action"] == "expect_topic" for step in steps):
        if env["mode"] != "fresh":
            raise Conflict("标题主题核验要求首次提问前为空标题。")
        env["initial_title"] = ""
    elif env["mode"] == "fresh" and d.get("dialogue_contract") and not d.get("answers"):
        from . import cycle_environment, delegate_dialogue
        if title := delegate_dialogue.initial_title(d["requirement"]):
            if not cycle_environment.placeholder(title):
                raise Conflict("初始标题不是可核对的新会话默认标题。")
            env["initial_title"] = title
    return env


def submission(rule, steps):
    """Compare the submitted data and preceding operations, never the proposed assertion text."""
    if steps and steps[0]["method"] == "UI" and conversation(rule, steps):
        actions = tuple((s["action"], s["selector"], s["value"]) for s in steps
                        if s["action"] not in {"open", "capture"} and not s["action"].startswith("expect_"))
        return _mode(rule, steps), actions


def _reject(scene, code, reason):
    if scene["status"] == "ready":
        scene.update(status="blocked", code=code, reason=reason,
                     suggestion="核对会话前提与关联的验收编号，不会在无法确认的会话中写入。")


def layout(cycle, scenes):
    """Build logical instances before sharing analysis. Invalid peers never own a new slot."""
    if not enabled(cycle):
        for scene in scenes.values():
            if cycle_business.requires_fresh(scene["rule"]):
                _reject(scene, "shared_target" if cycle.get("allow_writes") else "write_denied",
                        "新建会话需要写入和独立会话准备授权，不能在当前会话中代发。")
        return
    d = cycle["delegation"]
    forbidden = set()
    for line in "\n".join([d["requirement"], *d.get("answers", [])]).splitlines():
        if not _FORBIDDEN.search(_plain(line)):
            continue
        # Only a complete, explicitly scoped prohibition can be local.
        if (local := _LOCAL_BAN.fullmatch(line)) and local[1].upper() in scenes:
            forbidden.add(local[1].upper())
        else:
            forbidden.update(scenes)
            break
    order = TopologicalSorter({key: scene["depends_on"] for key, scene in scenes.items()})
    try:
        order.prepare()
    except CycleError:
        # The graph analyzer already quarantined cycles. Other components can run.
        pass
    while order.is_active():
        wave = order.get_ready()
        for identity in wave:
            scene = scenes[identity]
            rule = scene["rule"]
            if scene["status"] != "ready" or not (content := cycle_business.plan(rule, "")):
                continue
            steps = cycle_intent.plan(content, cycle["entry_path"])
            if not conversation(rule, steps):
                continue
            if identity in forbidden:
                _reject(scene, "setup_excluded", "原文或补充说明限制了新建会话或准备消息。")
                continue
            parents = {scenes[k]["environment"]["instance"] for k in scene["depends_on"]
                       if scenes[k].get("environment")}
            # A graph edge to another conversation reuses its exact business
            # instance, unless this AC explicitly requires an empty context.
            if _EMPTY.search(_plain(rule)) or cycle_business.requires_fresh(rule):
                parents.clear()
            if len(parents) > 1:
                _reject(scene, "ambiguous_session", "前置场景指向多个会话，无法唯一确定应续用的实例。")
                continue
            env = (dict(instance=next(iter(parents)), mode="continue") if parents else
                   _independent(d, identity, rule, steps))
            scene.update(environment=env, access="write")
        order.done(*wave)


def describe(env):
    return f"{_LABEL[env['mode']]} · 实例 {env['instance']}"


def expected(cycle, case):
    """Rebind a frozen case at dispatch, independent of its supplied environment."""
    fresh = case.get("auto_ui") and cycle_business.requires_fresh(case.get("basis", ""))
    if not enabled(cycle) or not case.get("auto_ui"):
        if fresh:
            raise Conflict("场景要求新建会话，缺少独立会话准备或写入授权。")
        return None
    source, steps = case.get("basis", ""), case.get("steps", [])
    if not conversation(source, steps):
        return None
    d = cycle.get("delegation", {})
    rows = [s for s in d.get("scenarios", []) if s["rule"] == source and s["status"] == "ready"]
    if len(rows) != 1 or not rows[0].get("environment"):
        raise Conflict("会话操作未绑定唯一测试实例，未启动写入。")
    scene = rows[0]
    env = scene["environment"]
    if fresh and env.get("mode") != "fresh":
        raise Conflict("场景要求新建会话，不能沿用已有会话。")
    content = cycle_business.plan(source, "")
    if not content or cycle_intent.plan(content, cycle["entry_path"]) != steps:
        raise Conflict("会话操作与原文核对的计划不符，未启动写入。")
    if env["mode"] == "continue":
        parents = {s["environment"]["instance"] for s in d["scenarios"]
                   if s["id"] in scene["depends_on"] and s.get("environment") and s["status"] == "ready"}
        if set(env) != {"instance", "mode"} or parents != {env["instance"]} or env["instance"] == scene["id"]:
            raise Conflict("待续用的会话与前置场景不一致。")
    elif env != _independent(d, scene["id"], source, steps):
        raise Conflict("独立测试会话与验收条件不一致。")
    return dict(env)


def impacts(scenarios):
    """Group identical direct failures. Track descendants by IDs, not error text."""
    by_id = {s["id"]: s for s in scenarios}
    affected = {i for i, s in by_id.items() if s["status"] != "ready"
                or s.get("execution_status") in {"failed", "blocked"}}
    children, groups = defaultdict(list), {}
    for key, scene in by_id.items():
        if key not in affected:
            continue
        parents = [ref for ref in scene["depends_on"] if ref in affected]
        inherited = scene["status"] == "dependent" or (
            scene["status"] == "ready" and scene.get("execution_status") == "blocked" and parents)
        if inherited and parents:
            for parent in parents:
                children[parent].append(key)
            continue
        code = scene.get("execution_status") or scene["code"]
        reason = scene.get("execution_reason") or scene["reason"]
        advice = scene.get("suggestion", "")
        group = groups.setdefault((code, reason, advice),
                                  dict(code=code, reason=reason, suggestion=advice, roots=[], affected=[]))
        group["roots"].append(key)
    for group in groups.values():
        seen = set(group["roots"])
        todo = deque(group["roots"])
        while todo:
            for child in children[todo.popleft()]:
                if child not in seen:
                    seen.add(child)
                    group["affected"].append(child)
                    todo.append(child)
    return list(groups.values())
