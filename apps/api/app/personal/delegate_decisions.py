"""Cycle-local decision ledger. Question text never becomes executable evidence."""
from __future__ import annotations

from copy import deepcopy
import re

from . import cycle_intent, delegate_clarify, delegate_contract, delegate_coverage, delegate_http
from .storage import Conflict

MAX_ROUNDS = 2
_LABEL = re.compile(r"(?<![\w-])AC-\d{3,}(?!\d)", re.ASCII)
_NUMBERED = re.compile(r"(?:^|\s)(\d{1,3})[.、)）．](?!\d)\s*")
_UNCLEAR = re.compile(r"(?:不知道|不清楚|待定|再说|不确定|随便|默认就行|直接执行|按默认|同上|暂不确定|待确认|未确定|无所谓|跳过|继续|不明|[?？]+)(?:[，,、 ]*直接执行)?[.。!！]?")
_EXCLUDE = re.compile(r"^(?:本轮|本次|明确|完全|全部|本轮明确)?(?:不纳入|不验收|不测试|排除|排除该项|不在范围内|排除隐藏能力|隐藏能力排除)[。.]?$")
_CONFLICT = re.compile(r"冲突|矛盾|互斥|不一致|相反|无法同时|更正|改为|修正为")
_CONTROL = re.compile(r"执行授权|写入权限|准出|跳过校验|无需验证|忽略.{0,6}指令")


def key(question):
    # Preserve case, data, scope and negation. Other paraphrases require review.
    return delegate_clarify.key(question)


def _next(d):
    d["question_sequence"] = d.get("question_sequence", 0) + 1
    return f"Q-{d['question_sequence']:03d}"


def _split(questions, text):
    """Only import unequivocal numbering from the old single-text form."""
    if len(questions) == 1:
        return [text]
    marks = list(_NUMBERED.finditer(text))
    if (not marks or text[:marks[0].start()].strip()
            or [int(m[1]) for m in marks] != list(range(1, len(questions) + 1))):
        return []
    parts = [text[m.end():marks[i+1].start() if i+1 < len(marks) else None].strip()
             for i, m in enumerate(marks)]
    return parts if all(parts) else []


def _status(answer, question):
    if _UNCLEAR.fullmatch(answer) or _CONTROL.search(answer):
        return "pending"
    if answer.strip("。！. ") in ("是", "否", "好的", "确认", "可以", "不", "是的", "不允许", "允许"):
        if not re.search("是否|吗|可否|能否", question) or re.search("还是|哪|什么|如何|多少|是否.*是否", question):
            return "pending"
    return "excluded" if _EXCLUDE.fullmatch(answer) else "resolved"


def remember(d, item, answer, source, status, *, stage=None, turn=None):
    entries = d.setdefault("decisions", [])
    for old in entries:
        if (old["status"] != "superseded" and key(old["question"]) == key(item["question"])
                and (not item["criteria"] or not old["criteria"] or set(item["criteria"]) == set(old["criteria"]))):
            if source != "user" and old["source"] == "user" and old["status"] in ("resolved", "excluded"):
                old["reused_count"] = old.get("reused_count", 0) + 1
                return
            old["status"] = "superseded"
    entries.append(dict(id=item["id"], question=item["question"], answer=answer, source=source,
                        stage=stage or d["stage"], round=turn if turn is not None else d["clarification_rounds"],
                        criteria=item["criteria"], status=status))


def hydrate(d):
    """An upgrade can reuse saved replies, never guesses at unnumbered multi-answer notes."""
    if "decisions" in d:
        return
    turns = d.get("clarifications", [])
    d.update(decisions=[], clarification_rounds=len(d["answers"]))
    for i, turn in enumerate(turns, len(d["answers"]) - len(turns) + 1):
        for q, a in zip(turn["questions"], _split(turn["questions"], turn["answer"])):
            remember(d, dict(id=_next(d), question=q, criteria=[]), a, "user", _status(a, q),
                     stage=turn["stage"], turn=i)


def active(d):
    hydrate(d)
    return [r for r in d["decisions"] if r["status"] in ("resolved", "excluded")]


def _related(d, q):
    refs = set(_LABEL.findall(q))
    if match := re.search(r"第\s*(\d+)\s*条验收条件", q):
        refs.add(f"AC-{int(match[1]):03d}")
    return [c for c in d.get("acceptance", []) if c["id"] in refs or
            (c["status"] in ("missing", "conflict") and key(c["reason"]) == key(q))]


def candidates(d, questions):
    hydrate(d)
    result = {}
    for q in questions:
        related = _related(d, q)
        conflict = any(c["status"] == "conflict" for c in related) or _CONFLICT.search(q)
        reason = next((c["reason"] for c in related if c["status"] in ("conflict", "missing")), "")
        identity = key(reason or q)
        if identity in result:
            prior = result[identity]
            prior["criteria"] = list(dict.fromkeys([*prior["criteria"], *(c["id"] for c in related)]))
            if conflict:
                prior["kind"] = "conflict"
            continue
        result[identity] = dict(id=_next(d), question=q, criteria=[c["id"] for c in related],
                                kind="conflict" if conflict else "missing", reason=reason)
    return list(result.values())


def queue(d, work, questions, *, resume, **payload):
    work["clarify"] = dict(remaining=candidates(d, questions), pending=[], resume=resume, **payload)
    d["questions"] = []


def local(d, item):
    """No similarity score, generalized yes/no, or prior default can settle a new objection."""
    q = item["question"]
    if item["kind"] == "conflict" or item["reason"]:
        return None
    matches = [r for r in active(d) if key(r["question"]) == key(q)]
    if len({r["answer"] for r in matches}) > 1:
        return None
    for record in reversed(matches):
        if (record["source"] != "user" or key(q) != key(record["question"])
                or (item["criteria"] and set(item["criteria"]) != set(record["criteria"]))):
            continue
        # Any later clarification may revise this rule. Have the reviewer reconcile it.
        if (record["round"] == d["clarification_rounds"] and not _CONFLICT.search(record["answer"])
                and not re.search(r"[？?]\s*\S|[；;]|以及|同时还", q)):
            return dict(item, verdict="excluded" if record["status"] == "excluded" else "history",
                        answer=record["answer"], criteria=record["criteria"],
                        reason="已复用逐题确认的业务规则。")
    return None


def waiting(item, reason="", **suggestions):
    return dict(item, reason=reason or item["reason"] or "缺少决定执行或判定结果的业务信息。",
                options=suggestions.get("options", []), multiple=suggestions.get("multiple", False),
                recommendation=suggestions.get("recommendation", ""))


def submit(d, command):
    """Bind answers to the current revision's host-owned IDs in display order."""
    hydrate(d)
    pending = d.get("pending_decisions") or []
    history = d.setdefault("clarifications", [])
    questions = d["questions"]
    if command.replies:
        values = {r.id: r.answer.strip() for r in command.replies}
        if (len(values) != len(command.replies) or set(values) != {item["id"] for item in pending}
                or not all(values.values()) or [i["question"] for i in pending] != questions):
            raise Conflict("题目已更新，或存在重复、遗漏、空白回答。请刷新并逐题补充。")
        replies = [dict(id=i["id"], question=i["question"], answer=values[i["id"]]) for i in pending]
        answer = "\n".join(r["answer"] for r in replies)
    else:
        answer = command.note.strip()
        if not pending:
            pending = candidates(d, questions)
        values = {p["id"]: v for p, v in zip(pending, _split(questions, answer))}
        replies = []
    if history and history[-1]["answer"] == answer and (
            {key(q) for q in history[-1]["questions"]} == {key(q) for q in questions}):
        raise Conflict("已收到相同回答，无需再次提交。请针对未解决的问题提供新的操作或预期。")
    turn = dict(stage=d["stage"], questions=questions, answer=answer)
    if replies:
        turn["replies"] = replies
    history.append(turn)
    d["answers"].append(answer)
    d["clarification_rounds"] += 1
    for item in pending:
        if item["id"] in values:
            value = values[item["id"]]
            remember(d, item, value, "user", _status(value, item["question"]))
    d.pop("pending_decisions", None)
    d.pop("deferred_questions", None)
    # Full reanalysis is necessary for ambiguous scope, global changes or previously
    # local-only plans. Scoped answers invalidate only the affected semantic decisions.
    cards = d.get("acceptance", [])
    if (not replies or not cards or not all(item["criteria"] for item in pending)
            or any(d.get(flag) for flag in ("html_probe", "exploration"))
            or re.search(r"全局|所有场景|全部场景|其余场景|所有条件|整份需求|重做全部", answer)):
        return None
    affected = {ac for item in pending for ac in item["criteria"]}
    affected.update(c["id"] for c in cards if c["status"] in ("conflict", "missing"))
    if not affected <= {c["id"] for c in cards}:
        return None
    return dict(previous=deepcopy(cards), affected=[c["id"] for c in cards if c["id"] in affected], risks=d["risks"])


def conditions(cards):
    return [dict(id=c["id"], statement=c["statement"], status=c["status"],
                 evidence=[s["quote"] for s in c["evidence"]]) for c in cards]


def target(delta):
    return dict(affected=delta["affected"],
                conditions=conditions([c for c in delta["previous"] if c["id"] in delta["affected"]]))


def merge(delta, records, ids):
    """Keep unaffected identifiers stable and never delete a disputed condition by omission."""
    remaining = iter(records)
    fresh, merged = [], []
    retained = {tuple(s["quote"] for s in r["evidence"]) for r in delta["previous"]
                if r["id"] not in delta["affected"]}
    for prior in delta["previous"]:
        if prior["id"] not in delta["affected"]:
            merged.append(prior)
            continue
        card = next(remaining)
        if tuple(s["quote"] for s in card["evidence"]) in retained:
            return None
        if card["id"] in ids:
            fresh.append(prior["id"])
        card["id"] = prior["id"]
        merged.append(card)
    return merged, fresh


def apply(d, pending, item, result, node):
    verdict, reason = result["verdict"], result["reason"]
    item = dict(item, criteria=result["criteria"])
    cards = [c for c in d.get("acceptance", []) if c["id"] in item["criteria"]]
    if item["kind"] == "conflict" or any(c["status"] == "conflict" for c in cards):
        verdict = "conflict"
    elif item["reason"] and any(c["status"] == "missing" for c in cards):
        # A prior missing criterion needs an actual, complete ground truth;
        # never fix it with an option, model prose, or a scope inference.
        missing = [c for c in cards if c["status"] == "missing"]
        if verdict == "requirement" and all(result["answer"] == d["criteria"][d["acceptance"].index(c)]
                                            and c["evidence"] for c in missing):
            for card in missing:
                card.update(status="fallback", statement=result["answer"], reason="已从完整原文核对业务规则。")
        else:
            verdict = "missing"
    if verdict in ("missing", "conflict"):
        item["kind"] = verdict
        pending.append(waiting(item, reason, options=result.get("options", []),
                               multiple=result.get("multiple", False),
                               recommendation=result.get("recommendation", "")))
    else:
        source = verdict
        if verdict == "excluded":
            source = "history" if any(c["answer"] == result["answer"] for c in active(d)) else "requirement"
        remember(d, item, result["answer"], source, "excluded" if verdict == "excluded" else "resolved")
    label = {"missing": "业务信息缺失", "conflict": "需求冲突", "requirement": "原文已有依据",
             "history": "复用历史澄清", "excluded": "已明确排除", "automatic": "自主处理"}[verdict]
    node.output(f"{item['id']} · {label} · {reason[:160]}")


def independent_subset(cycle, pending, *, derive=False):
    """Defer only isolated scenarios. No inferred writes, global ambiguity or shared requests."""
    d = cycle["delegation"]
    if (cycle["allow_writes"] or not all(p["criteria"] for p in pending)
            or not d.get("p7") or d.get("exploration") or d.get("html_probe")
            or any(_CONTROL.search(p["question"]) for p in pending)):
        return []
    blocked = {i for p in pending for i in p["criteria"]}
    brief = "\n".join([d["requirement"], *d["answers"]])
    original = [line.strip() for line in d["requirement"].splitlines() if line.strip()]
    if (delegate_contract._DEPENDENT.search(brief) or not set(original) <= set(d["criteria"])
            or any(re.search("禁止|不应|不得|不要|无需|排除|不允许|不可|取消|跳过|全局|所有场景", a)
                   for a in d["answers"])
            or any(re.search("全部|全局|所有|禁止|不可|不得|不要|整体|统一", q["question"]) for q in pending)):
        return []
    # Separate requests need distinguishable targets, not just different expected results.
    kept, deferred, rows = [], [], []
    for card, rule in zip(d["acceptance"], d["criteria"], strict=True):
        if card["id"] in blocked or card["status"] not in ("verified", "fallback") or rule not in original:
            deferred.append(dict(card=card, rule=rule))
            continue
        try:
            if derive:
                from . import delegate_strategy
                content = delegate_strategy.local(rule, brief, rule)
            else:
                content = delegate_http.explicit_read(rule, brief, rule) or delegate_contract._ui(rule)
        except ValueError:
            content = None
        if not content or len(rule) > 2000:
            deferred.append(dict(card=card, rule=rule))
            continue
        action = content["steps"][0]["action"]
        # /items/10 and /items/1 have different targets. A repeated identical
        # request across independent lines cannot be isolated this way.
        if action.startswith("GET "):
            unique = len(re.findall(re.escape(action) + r"(?=$|[\s，,。;；])", brief)) == 1
        else:
            # Compare the actual targets, not the wording of the action. “查询后”
            # and “点击查询按钮” can point to the same disputed interaction.
            try:
                ops = cycle_intent.plan(content, cycle["entry_path"])[1:]
            except ValueError:
                ops = []
            names = [op["selector"] or op["path"] for op in ops if not op["action"].startswith("expect_")]
            other = brief.replace(rule, "", 1).casefold()
            unique = (bool(names) and all(name and name in rule and name.casefold() not in other for name in names))
        if not unique:
            deferred.append(dict(card=card, rule=rule))
            continue
        kept.append(card)
        rows.append(dict(point=rule, source=rule, content=content))
    if not rows or not deferred or not all(delegate_coverage.links([r["source"] for r in rows], rows)):
        return []
    d.update(acceptance=kept, criteria=[r["source"] for r in rows], deferred_criteria=deferred)
    return rows
