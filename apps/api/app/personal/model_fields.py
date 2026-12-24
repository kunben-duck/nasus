"""Normalize a delegated reply against the exact contract for this node.

Only schema fields and explicitly mapped aliases enter validation. Progress and
correction messages contain host-owned names and array indices, never model text.
"""
from __future__ import annotations

import json
from types import UnionType
from typing import Annotated, Union, get_args, get_origin

from pydantic import BaseModel, ValidationError

from . import model_diagnostics, model_field_policy, node_output
from .provider import ModelError


class FieldConflict(ValueError):
    """Conflicting representations need a fresh answer, never last-write-wins."""


_ALIASES = {
    "acceptance_criteria": "criteria", "acceptanceCriteria": "criteria", "验收条件": "criteria",
    "clarifying_questions": "questions", "clarification_questions": "questions",
    "criterion": "statement", "condition": "statement", "text": "statement",
    "sources": "evidence", "source": "evidence", "source_quotes": "evidence", "quotes": "evidence",
    "criterion_id": "id", "ac_id": "id", "condition_id": "id", "decision": "verdict",
    "decisions": "reviews", "semantic_reviews": "reviews", "resolvedQuestions": "resolved_questions",
    "test_points": "points", "test_cases": "cases", "caseId": "case_id",
    "preconditions": "precondition", "test_steps": "steps", "operation": "action",
    "expected_result": "expected", "expectedResult": "expected", "expected_outcome": "expected",
    "预期结果": "expected", "操作": "action",
}


class UnsafeReply(ModelError):
    """A non-retryable reply. Path and category are host-owned labels."""
    def __init__(self, path, category, reason):
        self.path, self.category = path, category
        super().__init__(f"{path} · {category} · {reason}")


class UnsafeProposal(FieldConflict):
    """Untrusted suggestion that may be regenerated without performing any I/O."""
    def __init__(self, path, category, reason):
        self.path, self.category = path, category
        super().__init__(f"{path} · {category} · {reason}请仅返回本节点约定的业务字段。")


class Objection(FieldConflict):
    """An explicit veto outside its schema cannot be erased by a local fallback."""


class InvalidPoints(FieldConflict):
    """A strictly points-only response can be replanned from the reviewed conditions."""


def check_visible(value):
    # Hidden content may never become feedback or be executed after redaction.
    try:
        if json.loads(node_output.safe_json(value)) == value:
            return
    except (ValueError, RecursionError):
        pass
    raise ModelError("分析结果包含敏感信息或隐藏内容，已停止自动推进。")


class _Object(dict):
    """Detect duplicate keys before normal JSON decoding can overwrite one."""
    def __init__(self, pairs):
        super().__init__(pairs)
        self.duplicates = len(self) != len(pairs)
        self.original = pairs if self.duplicates else None


def _decode(text, path="$"):
    try:
        return json.loads(text, object_pairs_hook=_Object)
    except (ValueError, RecursionError):
        _visible(text, path)
        if path != "$":
            raise FieldConflict(f"{path} 为不完整或无效的 JSON 字符串，请直接返回完整数组。") from None
        raise FieldConflict("模型回复不是完整的 JSON 对象，请按指定格式返回。") from None


def _visible(item, path):
    # Check scalars rather than dictionaries. No key, including "source" or
    # "id", may cause the display layer to treat a model value as a trusted ID.
    if isinstance(item, (str, float)):
        try:
            check_visible(item)
        except ModelError:
            raise UnsafeReply(path, "敏感内容", "分析结果包含敏感信息或隐藏内容，已停止自动推进。") from None


def _plan_arrays(data, fields, errors):
    """Unwrap only complete top-level arrays and unambiguous single records."""
    changes = []
    if not isinstance(data, _Object):
        return changes
    for i, (key, value) in enumerate(data.original or data.items()):
        name = key if key in fields else _ALIASES.get(key)
        if name not in fields:
            continue
        encoded = isinstance(value, str) and value.lstrip().startswith(("[", "{"))
        if encoded:
            try:
                value = _decode(value, "$." + name)
            except FieldConflict as error:
                # Inspect the other fields for secrets before offering repair.
                errors.append(error)
                continue
        singleton = isinstance(value, _Object) and name != "questions"
        if singleton:
            value = [value]
        if encoded or singleton:
            if data.duplicates:
                data.original[i] = (key, value)
            data[key] = value
            cause = "JSON 字符串" if encoded else "单个对象"
            changes.append(f"已将 {name} 从{cause}还原为数组（{len(value)} 项）")
    return changes


def _points_only(plan):
    # Never discard missing or malformed decisions, unknown fields or nested
    # payloads by treating them as a recoverable list-shape error.
    if not isinstance(plan, dict) or plan.keys() != {"questions", "points", "reuse", "revisions"}:
        return False
    if any(plan[key] != [] for key in ("questions", "reuse", "revisions")):
        return False
    points = plan["points"]
    for item in points if isinstance(points, list) else [points]:
        if isinstance(item, list) or (isinstance(item, str) and item.lstrip().startswith(("[", "{"))):
            return False
        if isinstance(item, dict) and (item.keys() - {"title", "source"}
                                       or any(isinstance(v, (list, dict)) for v in item.values())):
            return False
    return True


def _veto(key, item):
    return ((key in {"passed", "approved_by_review", "valid"} and item in (False, "false", "no"))
            or (key in {"conflict", "conflicts", "blockers", "blocking_issues"} and item))


def _contract(annotation):
    """A mixed legacy/new array may contain both strings and typed objects."""
    if get_origin(annotation) is Annotated:
        return _contract(get_args(annotation)[0])
    if get_origin(annotation) in (UnionType, Union):
        models = [model for arg in get_args(annotation) if (model := _contract(arg))]
        return models[0] if len(models) == 1 else None
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return annotation


def _inspect(data, schema, *, plan):
    """Inspect all pairs, including duplicates, discarded subtrees and typed arrays.

    Defer repair until the complete reply has been assessed. A suggestion in
    the first row must never mask a secret or a veto in a later row.
    """
    proposal = objection = pending = conflict = None
    notices = []

    def visit(value, annotation, path):
        nonlocal proposal, objection, pending, conflict
        if isinstance(value, list):
            subtype = get_args(annotation)[0] if get_origin(annotation) is list else None
            for i, item in enumerate(value):
                visit(item, subtype, f"{path}[{i}]")
            return
        if not isinstance(value, _Object):
            _visible(value, path)
            return
        model = _contract(annotation)
        fields = model.model_fields if model else {}
        explained = any(value.get(k) for k in ("issues", "repairs", "questions") if k in fields)
        if value.duplicates:
            conflict = conflict or FieldConflict(f"模型回复 {path} 有重复字段，请按格式只保留每个字段一次。")
        elif plan and annotation is None and {"title", "source"} <= value.keys():
            conflict = conflict or FieldConflict(f"模型回复 {path} 附加字段包含额外测试点，请核对所有测试点。")
        for key, item in value.original or value.items():
            name = key if key in fields else _ALIASES.get(key)
            if name in fields:
                location = f"{path}.{name}"
                if ((item and name in {"questions", "issues", "repairs"})
                        or (name == "verdict" and item in ("missing", "conflict"))):
                    pending = pending or location
                visit(item, fields[name].annotation, location)
                continue
            label, disposition, category, reason = model_field_policy.classify(key, item)
            location = f"{path}.{label}"
            _visible(key, location)
            if disposition == "blocked":
                raise UnsafeReply(location, category, reason)
            if disposition == "repair" and not proposal:
                proposal = UnsafeProposal(location, category, reason)
            # Malformed values in known scalar fields are reported by Pydantic.
            # Only discarded objects are checked for misplaced business decisions.
            if fields or annotation is None:
                extra = _ALIASES.get(key, key)
                if ((not explained and _veto(key, item))
                        or (key in {"error", "errors", "objection", "objections"} and item)
                        or (extra == "verdict" and item in ("missing", "conflict"))):
                    objection = objection or location
                if item and (extra in {"questions", "issues", "repairs", "expected"}
                             or (plan and extra in {"points", "reuse", "revisions"})):
                    pending = pending or location
                    conflict = conflict or FieldConflict(f"模型回复 {location} 包含位置错误的业务字段，请按当前节点格式返回。")
            if fields or category != "冗余字段":
                notices.append((location, category, reason))
            visit(item, None, location)

    visit(data, schema, "$")
    if objection or ((proposal or conflict) and pending):
        raise Objection(f"模型回复 {objection or pending} 含未处理意见，请保留原问题并重新复核。")
    if conflict:
        raise conflict
    if proposal:
        raise proposal
    return notices, pending


def _report_filters(notices):
    # Limit database writes for large plans while keeping an accurate total.
    shown = 19 if len(notices) > 20 else len(notices)
    for path, category, reason in notices[:shown]:
        model_diagnostics.record(path, category, "filtered", reason)
    if len(notices) > shown:
        model_diagnostics.record("$", "冗余字段", "filtered", f"其余 {len(notices) - shown} 处附加字段已过滤。")


def _detail(error):
    # Do not interpolate values or Pydantic error messages.
    if "input" not in error:
        return ""
    value = error["input"]
    expected = {"list_type": "数组", "model_type": "对象", "string_type": "字符串"}.get(error["type"])
    if expected:
        actual = ("数组" if isinstance(value, list) else "对象" if isinstance(value, dict)
                  else "字符串" if isinstance(value, str) else "布尔值" if isinstance(value, bool)
                  else "null" if value is None else "数字")
        return f"（应为{expected}，实际为{actual}）"
    if error["type"] == "too_long" and isinstance(value, list):
        return f"（实际 {len(value)} 项，最多 {error['ctx']['max_length']} 项）"
    if error["type"] == "string_too_long":
        return f"（实际 {len(value.strip())} 字，最多 {error['ctx']['max_length']} 字）"
    if error["type"] == "string_too_short":
        return "（不能为空）"
    return ""


def feedback(schema, errors):
    """Report at most three actionable paths. Suppress values and union branch labels."""
    findings = []
    for error in errors:
        annotation, path = schema, "$"
        for key in error["loc"]:
            if isinstance(key, int) and get_origin(annotation) is list:
                path += f"[{key}]"
                annotation, = get_args(annotation)
                continue
            model = _contract(annotation)
            if model and key in model.model_fields:
                path += "." + key
                annotation = model.model_fields[key].annotation
            elif not model or key != model.__name__:
                break
        else:
            detail = _detail(error)
            if path != "$" or detail:
                issue = "缺少" if error["type"] == "missing" else "检查"
                findings.append(issue + " " + path + detail)
                if len(findings) == 3:
                    break
    return "、".join(findings) + "。" if findings else ""


def validate(schema, text, *, plan=False):
    """Check visibility before projection, then validate the complete typed reply."""
    dropped = mapped = wrapped = 0
    aliases = set()

    def project(value, annotation, path):
        nonlocal dropped, mapped, wrapped
        if isinstance(value, list) and get_origin(annotation) is list:
            item_type, = get_args(annotation)
            return [project(item, item_type, f"{path}[{i}]") for i, item in enumerate(value)]
        if not isinstance(value, dict) or not (model := _contract(annotation)):
            return value
        fields, result = model.model_fields, {}
        for key, item in value.items():
            name = key if key in fields else _ALIASES.get(key)
            if name not in fields:
                dropped += 1
                continue
            if key != name:
                mapped += 1
                aliases.add(f"{key} → {name}")
            location = f"{path}.{name}"
            if name == "evidence" and get_origin(fields[name].annotation) is list and isinstance(item, str):
                wrapped += 1
                item = [item]
            part = project(item, fields[name].annotation, location)
            if name in result and json.dumps(result[name], sort_keys=True) != json.dumps(part, sort_keys=True):
                raise FieldConflict(f"模型回复 {location} 与别名的值冲突，请只返回标准字段 {name}。")
            result[name] = part
        return result

    data = _decode(text)
    errors = []
    changes = _plan_arrays(data, schema.model_fields, errors) if plan else []
    try:
        notices, pending = _inspect(data, schema, plan=plan)
        try:
            if errors:
                raise errors[0]
            projected = project(data, schema, "$")
        except FieldConflict as exc:
            if pending:
                raise Objection(f"{exc}请保留 {pending} 中未处理的意见。") from None
            raise
    except RecursionError:
        raise UnsafeReply("$", "嵌套过深", "模型回复结构过深，无法完整核验。") from None
    try:
        result = schema.model_validate(projected)
    except ValidationError as exc:
        if pending:
            hint = feedback(schema, exc.errors())
            raise Objection(f"{hint}请保留 {pending} 中未处理的意见并重新复核。") from None
        if plan and not dropped and _points_only(projected):
            hint = feedback(schema, exc.errors())
            raise InvalidPoints("测试点设计结果的字段校验未通过。" + hint) from None
        raise
    if changes or dropped or mapped or wrapped:
        if dropped:
            _report_filters(notices)
            paths = "、".join(path for path, _, _ in notices[:3])
            known = f"（含{paths}）" if paths else ""
            changes.append(f"已过滤 {dropped} 个冗余字段{known}")
        if mapped:
            changes.append(f"已转换 {mapped} 个字段别名（{'、'.join(sorted(aliases))}）")
        if wrapped:
            changes.append(f"已将 {wrapped} 条单段原文转为证据列表")
        node_output.publish("progress", "，".join(changes) + "，结构校验通过。")
    return result
