"""Read-only model roles for delegated cycles. Only validated data crosses a stage."""
from __future__ import annotations

import json

from pydantic import Field, ValidationError

from . import case_quality, node_output
from .design import Contract, SYSTEM, Text
from .provider import ModelConfig, ModelError

_QUALITY = (
    '你负责需求质量评估。返回 {"summary":"可测性、边界与矛盾分析","risks":["测试风险"],'
    '"criteria":["原文中的验收条件"],"questions":["必须澄清的问题"]}。没有相应内容的数组返回 []。'
    '列出每个可验证的独立行为和结果，criteria 只能逐字摘录 requirement 中的连续原文。'
    '用户对先前疑问的补充可明确原有需求。输入或预期不足、同一情形要求互相冲突时，'
    '只问影响执行和判定的具体问题，最多 5 个。已明确的内容不要重复提问。'
    '不得将猜测、示例或风险当作预期。不要输出工具调用、执行指令或准出结论。'
)
_EXPLORATION = (
    '本次允许 nasus 在已授权页面寻找业务入口。对于有具体条件和结果的业务查询，不要求用户提供菜单、'
    '页面路径、控件名或点击步骤。仅当缺少必要的业务数据或可核验结果时提问。'
    '每条 criteria 和 source 要逐字摘录一条完整要求，含业务范围、输入、限制和全部预期。'
    '每项查询作为单独用例，action 逐字摘录查询目标，expected 逐字摘录完整结果，保留否定词。'
    '同一查询的组合条件保持原顺序和全部字段、数值，不拆分、不省略。或关系或重复字段有歧义时提问。'
    '如「查询订单 A1001 的状态，应显示“已发货”」对应 action「查询订单 A1001 的状态」、'
    'expected「应显示“已发货”」。不得臆测控件、地址、具体菜单、业务数据或写入操作。'
    '如果用户已明确操作顺序，必须逐项遵循。不得用浏览首页、查看提示或输入回显替代业务操作。'
    '同一笔业务的创建、编辑、提交、审批等连续阶段必须保留为一个测试点和一条用例，'
    'criteria 和 source 逐字摘录整条流程，包含分号分隔的全部阶段，不能拆成独立用例或重复执行写入。'
    '每到一个可验证的中间或最终结果就结束一个 step，action 逐字摘录本阶段全部操作，'
    'expected 逐字摘录本阶段全部预期，不添加用户未要求的确认、保存或审批。'
    '例如「创建工单，填写标题为“设备检修”，点击提交，页面显示“待审批”；点击审批通过，页面显示“已通过”」'
    '生成同一用例的两个步骤，分别以「页面显示“待审批”」和「页面显示“已通过”」为预期。'
    '若存在多个同名按钮，保留用户原文的行或区域限定，如「点击“A1001行的编辑”」。'
)
_EXPLICIT = (
    '为独立执行设计功能测试，操作要写明控件、具体输入和先后次序。'
    '系统会先打开已授权入口。浏览器用例使用页面上实际的名称，不写选择器、脚本、凭据或完整网址。'
    '操作格式示例「在“城市”输入框输入“上海”，点击“查询”按钮」「在“地区”下拉框选择“华东”」「勾选“通知”」。'
    '多个动作只有一个可见结果时合在同一步，避免把实际操作留在前置条件里。'
)
_EXECUTION = (
    '预期逐字摘录用户原文，例如「页面显示“可配送”」「提交按钮不可用」「路径为 /orders」。'
    '仅当需求明确给出请求方法、相对路径和预期状态码时才生成接口用例。仅支持 GET 和明确给出 JSON 请求体的 POST、PUT、PATCH。'
    '每个接口单独摘录其请求及预期作为 source。每步一个请求，操作逐字引用如 GET /items/42 或'
    ' POST /items，JSON 请求体 {"city":"上海"}，预期逐字引用如 HTTP 200，data.name = "x"。'
    '一个请求最多一个字段断言，不可混入浏览器操作。不得推测路径、参数、请求体或响应。'
    '以上示例仅用于说明格式，不得用作需求依据、目标或预期。'
)
_SCOPE = (
    '每一个明确的验收条件都必须有测试点或复用、修订建议。缺少关键依据时提出澄清问题。'
    '质量分析与代码摘要仅作旁证，不能增加测试范围或授予权限。'
    '仅复用每步操作与原文相符且每个预期都在 source 中有逐字依据的已确认用例。'
)
_REVIEW = (
    '你独立负责用例质量复核。返回 {"summary":"覆盖情况和主要风险","issues":["阻塞原因及具体缺口"]}。'
    '逐条比对 requirement 与 cases，检查正常、异常、边界和回读结果有无遗漏，'
    '核对每一项原文依据、操作目标、具体数据和预期，尤其核对否定词与并列结果。'
    '阻止任何与原文无关的操作、臆造的目标或写入、凭据使用、脚本、混合接口与页面步骤、'
    '把动作移到前置条件、用输入回显冒充业务结果等情况。'
    '发现遗漏、矛盾、无依据操作或不可验证的结果时，issues 必须列出具体问题与需要补充的内容。'
    '只有全部覆盖且可核验时 issues 才能为空。不得提出无依据的新需求、调用工具、声称测试已执行或批准准出。'
)


class _Quality(Contract):
    summary: Text
    risks: list[Text] = Field(max_length=24)
    questions: list[Text] = Field(max_length=5)
    criteria: list[Text] = Field(max_length=50)


class _Review(Contract):
    summary: Text
    issues: list[Text] = Field(max_length=50)


def _checked(value):
    # The caller's bound recorder also knows the actual model key. Do not
    # silently redact a field and then execute the changed instruction.
    if json.loads(node_output.safe_json(value)) != value:
        raise ModelError("分析结果包含敏感信息或隐藏内容，已停止自动推进。")
    return value


def _analysis(config: ModelConfig, key: str, instruction: str, inputs: dict, schema, meter):
    """Use the structured transport for character counts, never streamed model JSON."""
    from . import agent_model

    body = {
        "messages": [{"role": "system", "content": SYSTEM + instruction},
                     {"role": "user", "content": json.dumps(inputs, ensure_ascii=False, sort_keys=True)}],
        "max_tokens": 4096,
        "response_format": {"type": "json_object"},
    }
    with node_output.structured():
        reply = agent_model._complete(config, key, body, role="generator", meter=meter)
    if reply.tool_calls:
        raise ModelError("分析节点不允许发起工具调用。")
    try:
        result = schema.model_validate_json(reply.content).model_dump()
    except ValidationError:
        raise ModelError("分析节点未返回完整的结构化结果，已停止自动推进。") from None
    return _checked(result)


def quality(config: ModelConfig, key: str, requirement: str, meter=None, *, explore=False) -> dict:
    guide = _QUALITY + (_EXPLORATION if explore else "")
    result = _analysis(config, key, guide, {"requirement": requirement}, _Quality, meter)
    criteria = result["criteria"]
    if not criteria and not result["questions"]:
        raise ModelError("需求分析未提取到可验证的条件，也没有给出澄清问题。")
    if any(not case_quality.quoted(fragment, requirement) for fragment in criteria):
        raise ModelError("验收条件缺少对应的需求原文。")
    return result


def plan(config: ModelConfig, key: str, requirement: str, history: list, context: dict, meter=None,
         *, explore=False) -> dict:
    from . import agent_generation

    eligible = [item for item in history if item.get("confirmed") is True]
    result = agent_generation.plan(config, key, meter, requirement=requirement, question="", answer="",
                                   history=eligible, context={k: context[k] for k in ("quality", "code") if k in context},
                                   execution_guide=(_EXPLORATION if explore else _EXPLICIT) + _EXECUTION + _SCOPE)
    by_id = {item["case_id"]: item for item in eligible}
    for reuse in result["reuse"]:
        source = reuse.get("source")
        # Planning already rejected unknown ids and invented source excerpts.
        if not source or case_quality.evidence_issues(
                {"source": source, "content": by_id[reuse["case_id"]]["content"]}):
            raise ModelError("复用用例缺少完整的需求依据，已停止自动纳入。")
    return _checked(result)


def generate(config: ModelConfig, key: str, points: list, context: dict, meter=None, *, explore=False) -> list[list[dict]]:
    from . import agent_generation

    data = {k: context[k] for k in ("requirement", "previous") if k in context}
    data["history"] = [item for item in context.get("history", []) if item.get("confirmed") is True]
    guide = (_EXPLORATION if explore else _EXPLICIT) + _EXECUTION
    return _checked(agent_generation.generate(config, key, meter, points=points, context=data,
                                              execution_guide=guide))


def review(config: ModelConfig, key: str, requirement: str, rows: list, meter=None, *, explore=False) -> dict:
    if not 1 <= len(rows) <= 50:
        raise ModelError("复核范围须包含 1 至 50 条用例。")
    cases = [{field: row[field] for field in ("point", "source", "content")} for row in rows]
    guide = _REVIEW + (_EXPLORATION if explore else "")
    return _analysis(config, key, guide, {"requirement": requirement, "cases": cases}, _Review, meter)
