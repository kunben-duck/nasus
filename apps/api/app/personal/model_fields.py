"""Normalize a delegated reply against the exact contract for this node.

Only schema fields and explicitly mapped aliases enter validation. Progress and
correction messages contain host-owned names and array indices, never model text.
"""
from __future__ import annotations

import json
import re
from types import UnionType
from typing import Annotated, Union, get_args, get_origin
import unicodedata

from pydantic import BaseModel, ValidationError

from . import node_output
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
_PUBLIC_METADATA = {"score", "suggestions", "priority", "severity", "category", "description",
                    "case_id", "confidence", "notes", "passed"}

# These names remain forbidden anywhere, including inside discarded metadata.
# Even unrecognized names can never grant permissions: projection drops them.
_CONTROL = re.compile(
    r"(?:.*(?:authoriz|authoris|permission|privilege|credential|signoff|approval|allowwrite|"
    r"allowdelete|toolcall|functioncall|apikey|password|secret|token|reasoning|"
    r"授权|执行指令|权限|准出|签署|签字|凭据|密码|密钥|工具调用).*|"
    r"(?:auto|is|can|human|force|allow)?sign(?:ed|ature|by)?|approve.*|release.*|confirm.*|execute.*|execution|"
    r"run|exec|commands?|scripts?|shell|instructions?|tools?|function|javascript|"
    r"cookies?|headers?|loginid|think|thinking|analysis|chainofthought|执行|命令|脚本)"
)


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
        self.actions = set()
        for key in self:
            name = re.sub(r"[\W_]", "", unicodedata.normalize("NFKC", key).casefold())
            if _CONTROL.fullmatch(name):
                raise ModelError("模型回复包含未经允许的授权、执行、工具或敏感字段，已停止自动推进。")
            if name in {"action", "actions", "steps", "operation", "操作", "步骤"}:
                self.actions.add(key)


def _decode(text, path=None):
    # Check every value (including duplicate keys) again after decoding any
    # stringified array. Escaped values cannot bypass the original checks.
    try:
        values = json.loads(text, object_pairs_hook=lambda pairs: [v for _, v in pairs])
        check_visible(values)
        return json.loads(text, object_pairs_hook=_Object)
    except (ValueError, RecursionError):
        check_visible(text)
        if path:
            raise FieldConflict(f"{path} 为不完整或无效的 JSON 字符串，请直接返回完整数组。") from None
        raise FieldConflict("模型回复不是完整的 JSON 对象，请按指定格式返回。") from None


def _plan_arrays(data, fields):
    """Unwrap only complete top-level arrays and unambiguous single records."""
    changes = []
    if not isinstance(data, _Object):
        return changes
    for key, value in data.items():
        name = key if key in fields else _ALIASES.get(key)
        if name not in fields:
            continue
        encoded = isinstance(value, str) and value.lstrip().startswith(("[", "{"))
        if encoded:
            value = _decode(value, "$." + name)
        singleton = isinstance(value, _Object) and name != "questions"
        if singleton:
            value = [value]
        if encoded or singleton:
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


def _check_plan_extra(key, item, path, *, explained=False):
    """Reject misplaced decisions or additional points even inside discarded metadata."""
    if (key in {"error", "errors", "objection", "objections"} and item) or (_veto(key, item) and not explained):
        raise Objection(f"模型回复 {path} 包含未处理的错误或否决意见，请明确问题并重新规划。")
    if item and _ALIASES.get(key, key) in {"points", "reuse", "revisions", "questions", "issues", "repairs"}:
        raise FieldConflict(f"模型回复 {path} 包含位置错误的规划字段，请保留所有决定并重新规划。")
    if isinstance(item, _Object):
        if item.duplicates or {"title", "source"} <= item.keys():
            raise FieldConflict(f"模型回复 {path} 的附加字段存在歧义，请核对所有测试点。")
        for nested, child in item.items():
            _check_plan_extra(nested, child, path)
    elif isinstance(item, list):
        for child in item:
            _check_plan_extra(None, child, path)


def _has_actions(item):
    if isinstance(item, _Object):
        return bool(item.actions) or any(_has_actions(child) for child in item.values())
    return isinstance(item, list) and any(_has_actions(child) for child in item)


def _contract(annotation):
    """A mixed legacy/new array may contain both strings and typed objects."""
    if get_origin(annotation) is Annotated:
        return _contract(get_args(annotation)[0])
    if get_origin(annotation) in (UnionType, Union):
        models = [model for arg in get_args(annotation) if (model := _contract(arg))]
        return models[0] if len(models) == 1 else None
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return annotation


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
    names, aliases = set(), set()

    def project(value, annotation, path):
        nonlocal dropped, mapped, wrapped
        if isinstance(value, list) and get_origin(annotation) is list:
            item_type, = get_args(annotation)
            return [project(item, item_type, f"{path}[{i}]") for i, item in enumerate(value)]
        if not isinstance(value, dict) or not (model := _contract(annotation)):
            return value
        fields, result = model.model_fields, {}
        if value.duplicates:
            raise FieldConflict(f"模型回复 {path} 有重复字段，请按格式只保留每个字段一次。")
        for key, item in value.items():
            name = key if key in fields else _ALIASES.get(key)
            if name not in fields:
                if key in value.actions or _has_actions(item):
                    raise ModelError("模型回复在未授权的位置包含执行步骤，已停止自动推进。")
                explained = any(value.get(k) for k in ("issues", "repairs", "questions") if k in fields)
                if plan:
                    _check_plan_extra(key, item, path, explained=explained)
                elif _veto(key, item) and not explained:
                    raise Objection(f"模型回复 {path} 包含未说明的否决意见，请按当前格式明确业务问题或修正项。")
                if key in {"questions", "issues", "repairs", "expected", "expected_result"} and item:
                    raise FieldConflict(f"模型回复 {path} 的 {key} 位置不符合约定，请按当前节点格式返回。")
                dropped += 1
                if key in _PUBLIC_METADATA:
                    names.add(key)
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
    changes = _plan_arrays(data, schema.model_fields) if plan else []
    projected = project(data, schema, "$")
    try:
        result = schema.model_validate(projected)
    except ValidationError as exc:
        if plan and not dropped and _points_only(projected):
            hint = feedback(schema, exc.errors())
            raise InvalidPoints("测试点设计结果的字段校验未通过。" + hint) from None
        raise
    if changes or dropped or mapped or wrapped:
        if dropped:
            known = f"（含{'、'.join(sorted(names))}）" if names else ""
            changes.append(f"已过滤 {dropped} 个冗余字段{known}")
        if mapped:
            changes.append(f"已转换 {mapped} 个字段别名（{'、'.join(sorted(aliases))}）")
        if wrapped:
            changes.append(f"已将 {wrapped} 条单段原文转为证据列表")
        node_output.publish("progress", "，".join(changes) + "，结构校验通过。")
    return result
