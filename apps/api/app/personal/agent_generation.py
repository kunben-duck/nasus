"""JSON-only planning and case drafts for the personal agent's generator role."""
from __future__ import annotations

import json
import re
import unicodedata

from pydantic import ConfigDict, Field, ValidationError

from . import agent_model, planning
from .design import SYSTEM, Case, Contract, Text
from .provider import ModelConfig, ModelError

_EVIDENCE = (
    "只把用户明确给出的结果作为预期。历史、问题中的示例、代码和变更报告只供比对，"
    "不是需求，不用它们补全缺失的结果、角色、阈值、提示文案或异常规则。"
    "比对全部 history，包括未绑定、导入和未确认的用例。按前置条件、输入与操作判断场景，"
    "不能仅比较标题或编号。已确认不代表已执行。"
)
_PLAN = (
    '返回 {"questions":["需要澄清的问题"],"points":[{"title":"新增测试点","source":"用户原文"}],'
    '"reuse":[{"case_id":"历史用例ID","reason":"复用理由"}],'
    '"revisions":[{"case_id":"历史用例ID","reason":"冲突及变更理由","source":"用户原文",'
    '"content":{"title":"用例标题","precondition":"前置条件",'
    '"steps":[{"action":"操作","expected":"预期"}]}}]}。四个数组都必须有，无内容返回 []。'
    "明确部分立即规划；仅针对预期缺失或有歧义的部分提问，最多 5 问，不阻塞其他独立场景。"
    "source 必须逐字摘录 requirement 或 answer 中包含条件和预期的连续原文，不拼接、不改写。"
    "同一场景只选择一个历史版本，优先已确认用例。预期一致则 reuse；同场景已确认的预期"
    "与新需求冲突时必须对原 case_id 输出 revisions 草稿，不可复用旧预期或另建同场景测试点。"
    "只有未确认历史且预期冲突时提请用户核对，不可修订未确认版本。"
    "保留原前置条件与各步操作，只修改有依据的预期，新预期逐字摘录自 source，保留否定词。"
    "只对历史未覆盖的明确场景输出 points，至多 24 个。合并重复项，新增和修订分别引用各自的原文片段。"
    "不要为同一条历史用例提供多个决定，不输出确认或执行状态。"
)
_FOLLOW_UP = (
    "这是单个问题的补充回答。本轮只处理 question 对应且由 answer 澄清的内容，"
    "requirement 仅提供原始语境，不重做其他已明确的部分，不重复其他待答问题。"
    "若本问题仍缺预期，仅追问缺失的信息。"
)
_BATCH = (
    "每个测试点的 source 是本点唯一的预期依据。expected 必须逐字摘录该 source 中"
    "完整的可观察结果片段，不能改写或去掉否定词。把没有独立预期的准备动作放在前置条件。"
    "context 中的原始需求仅作背景；不扩展到其他测试点，不重复历史场景或批内用例。"
)


class _Point(Contract):
    title: Text
    source: Text


class _Reuse(Contract):
    case_id: Text
    reason: Text


class _Revision(_Reuse):
    source: Text
    content: Case


class _Plan(Contract):
    questions: list[Text] = Field(max_length=5)
    points: list[_Point] = Field(max_length=24)
    reuse: list[_Reuse]
    revisions: list[_Revision]


class _Historical(Contract):
    # Project metadata is not part of the generator's evidence.
    model_config = ConfigDict(extra="ignore")
    case_id: Text
    revision: int = Field(ge=1)
    confirmed: bool
    content: Case
    number: str | None = None
    imported: bool | None = None


def _request(config, key, meter, instruction, inputs, schema):
    body = {
        "messages": [
            {"role": "system", "content": SYSTEM + _EVIDENCE + instruction},
            {"role": "user", "content": json.dumps(inputs, ensure_ascii=False, sort_keys=True)},
        ],
        "max_tokens": planning.PROMPTS["batch"][1],
        "response_format": {"type": "json_object"},
    }
    # The ledger must see the actual response, even when its JSON fails validation.
    reply = agent_model._complete(config, key, body, role="generator", meter=meter)
    if reply.tool_calls:
        raise ModelError("生成模型应只返回 JSON 对象，不能调用工具。")
    try:
        return schema.model_validate_json(reply.content)
    except ValidationError:
        fields = "questions、points、reuse、revisions" if schema is _Plan else "items、number、cases"
        raise ModelError(f"生成模型回复不符合 JSON 格式，请检查 {fields} 及用例步骤、预期。") from None


def _history(rows):
    try:
        records = [_Historical.model_validate(row) for row in rows]
    except (TypeError, ValidationError):
        raise ModelError("历史用例缺少版本、确认状态或有效的用例内容。") from None
    cases = {record.case_id: record for record in records}
    if len(cases) != len(records):
        raise ModelError("历史用例编号重复，请检查当前版本。")
    return cases, [record.model_dump(exclude_none=True) for record in records]


def _normalized(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def _scenario(case):
    # Actions may contain case-sensitive or whitespace-sensitive test inputs.
    return case.precondition.strip(), tuple(s.action for s in case.steps)


def _unique(values, label):
    keys = [_normalized(value) for value in values]
    if len(keys) != len(set(keys)):
        raise ModelError(f"生成模型返回了重复的{label}，请合并相同场景。")


_NEGATION = re.compile(r"(?:不|未|禁止|不可|不会|不得|不能|不再|无需|没有|\bnot|\bnever)\s*$", re.I)


def _quoted(fragment, source):
    # A literal substring can still reverse the rule by cutting off its negation.
    return any(not _NEGATION.search(source, 0, match.start())
               for match in re.finditer(re.escape(fragment), source))


def _check_expectations(case, source, previous=None):
    changed = False
    for i, step in enumerate(case.steps):
        if previous and step.expected == previous.steps[i].expected:
            continue
        changed = True
        if not _quoted(step.expected, source):
            raise ModelError("用例预期缺少对应的用户原文依据，请明确预期后再生成。")
    if not changed:
        raise ModelError("修订草稿未改变原用例预期，请复用历史用例。")


def plan(config: ModelConfig, key: str, meter, *, requirement: str, answer: str, question: str,
         history: list, context: dict) -> dict:
    """Plan only the current question on follow-up; never apply a historical edit."""
    cases, records = _history(history)
    inputs = {"requirement": requirement, "question": question, "answer": answer,
              "history": records, "context": context}
    result = _request(config, key, meter, _PLAN + (_FOLLOW_UP if question or answer else ""), inputs, _Plan)
    if not (result.questions or result.points or result.reuse or result.revisions):
        raise ModelError("生成模型未提供测试点、澄清问题或历史用例处理建议。")
    _unique(result.questions, "问题")
    _unique((p.title for p in result.points), "测试点")
    for item in [*result.points, *result.revisions]:
        if not _quoted(item.source, requirement) and not _quoted(item.source, answer):
            raise ModelError("测试点或修订依据必须逐字摘录需求或澄清回答原文，不能引用问题、历史或报告。")
    revised_sources = {item.source for item in result.revisions}
    if any(point.source in revised_sources for point in result.points):
        raise ModelError("同一原文依据同时用于新增和修订，请分别明确各场景的范围。")
    decided = set()
    for item in [*result.reuse, *result.revisions]:
        if item.case_id not in cases:
            raise ModelError("模型引用了本次历史范围外的用例。")
        record = cases[item.case_id]
        scenario = _scenario(record.content)
        if scenario in decided:
            raise ModelError("同一历史场景不能重复复用或修订。")
        decided.add(scenario)
        if isinstance(item, _Revision):
            if not record.confirmed:
                raise ModelError("只能对已确认的历史用例提出修订，请先核对未确认版本。")
            if _scenario(item.content) != scenario:
                raise ModelError("修订草稿改变了原用例的前置条件或操作，请核对是否为同一场景。")
            _check_expectations(item.content, item.source, record.content)
    return result.model_dump()


def generate(config: ModelConfig, key: str, meter, *, points: list, context: dict) -> list[list[dict]]:
    """Generate a single numbered batch and restore the caller's point order."""
    if not 1 <= len(points) <= planning.BATCH_SIZE:
        raise ModelError("每批需要 1 到 3 个测试点。")
    try:
        selected = [_Point(title=p["title"], source=p["source"]) for p in points]
    except (KeyError, TypeError, ValidationError):
        raise ModelError("测试点缺少标题或用户原文依据。") from None
    _unique((p.title for p in selected), "测试点")
    cases, records = _history(context.get("history", []))
    inputs = {"points": [{"number": n, **p.model_dump()} for n, p in enumerate(selected, 1)],
              "history": records, "context": {k: v for k, v in context.items() if k != "history"}}
    batch = _request(config, key, meter, planning.BATCH + _BATCH, inputs, planning.Batch)
    numbered = {item.number: item.cases for item in batch.items}
    if len(numbered) != len(batch.items) or set(numbered) != set(range(1, len(selected) + 1)):
        raise ModelError("生成模型必须为本批每个测试点返回一组用例，编号不能缺失、重复或越界。")
    titles = {_normalized(row.content.title) for row in cases.values()}
    scenarios = {_scenario(row.content) for row in cases.values()}
    groups = []
    for number, point in enumerate(selected, 1):
        group = numbered[number]
        if len(group) > 3:
            raise ModelError("每个测试点只允许生成 1 到 3 条用例。")
        for case in group:
            title, scenario = _normalized(case.title), _scenario(case)
            if title in titles or scenario in scenarios:
                raise ModelError("用例标题或场景与历史或本批重复。同场景请复用，预期冲突请修订原用例。")
            _check_expectations(case, point.source)
            titles.add(title)
            scenarios.add(scenario)
        groups.append([case.model_dump() for case in group])
    return groups
