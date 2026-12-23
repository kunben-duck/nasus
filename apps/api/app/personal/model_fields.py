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

from pydantic import BaseModel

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
            if path != "$":
                issue = "缺少" if error["type"] == "missing" else "检查"
                findings.append(issue + " " + path)
                if len(findings) == 3:
                    break
    return "、".join(findings) + "。" if findings else ""


def validate(schema, text):
    """The caller has checked all raw values, including duplicates, for hidden content."""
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
                if ((key in {"passed", "approved_by_review", "valid"} and item in (False, "false", "no"))
                        or (key in {"conflict", "conflicts", "blockers", "blocking_issues"} and item)):
                    if not any(value.get(k) for k in ("issues", "repairs", "questions") if k in fields):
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

    data = json.loads(text, object_pairs_hook=_Object)
    result = schema.model_validate(project(data, schema, "$"))
    if dropped or mapped or wrapped:
        changes = []
        if dropped:
            known = f"（含{'、'.join(sorted(names))}）" if names else ""
            changes.append(f"已过滤 {dropped} 个冗余字段{known}")
        if mapped:
            changes.append(f"已转换 {mapped} 个字段别名（{'、'.join(sorted(aliases))}）")
        if wrapped:
            changes.append(f"已将 {wrapped} 条单段原文转为证据列表")
        node_output.publish("progress", "，".join(changes) + "，结构校验通过。")
    return result
