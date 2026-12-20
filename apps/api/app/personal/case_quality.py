"""Deterministic checks shared by generation and the human review screens."""
from __future__ import annotations

import re
import unicodedata


def normalized(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def scenario(case):
    # Keep case and spaces in user-entered data significant.
    return case.precondition.strip(), tuple(s.action for s in case.steps)


_NEGATION = re.compile(r"(?:不|未|禁止|不可|不会|不得|不能|不再|无需|没有|无法|拒绝|不允许|不应|不应该|\bnot|\bnever)\s*$", re.I)
_GENERIC = re.compile(
    r"(?:操作|系统|功能|页面|流程|显示|结果|返回|处理|执行|响应)?(?:正常|正确|符合预期|如预期|按预期|无异常|成功|失败|通过|待定|略)"
    r"|(?:同上|见需求|检查结果|进行测试|执行操作|验证功能|按要求操作|TODO|TBD|as expected|works?|ok|success)", re.I)


def quoted(fragment, source):
    return bool(fragment) and any(not _NEGATION.search(source, 0, match.start())
                                  for match in re.finditer(re.escape(fragment), source))


def outcome_hint(source):
    """Point the model to a verbatim result, never infer an unstated outcome."""
    match = re.fullmatch(r"[^。；;\n]+?(?:后|时)[，,]\s*([^。；;\n]+)[。]?", source.strip())
    return match[1] if match else ""


def joint_outcome_missing(source, steps):
    hint = outcome_hint(source)
    if not hint:
        return False
    parts = re.split(r"(?:并且|且|并)(?=不|未|无|禁止|拒绝|保持|仍)", hint)
    return len(parts) > 1 and any(not any(part.strip() in s["expected"] for s in steps)
                                  for part in parts if part.strip())


def group_readback(case):
    """Attach a delayed assertion to the read that actually observes it."""
    steps = []
    for step in case.steps:
        if (steps and step.expected == steps[-1].expected
                and re.search("保存|提交|写入", steps[-1].action)
                and re.match(r"(?:通过[^；。]{1,40})?(?:刷新|重载|重新打开|重新进入|再次访问|回读)", step.action)
                and re.search("刷新|重载|重新|再次|回读|不保存|不写入", step.expected)
                and not re.search("再次保存|并保存|修改|提交|写入", step.action)):
            action = steps[-1].action + "；" + step.action
            if len(action) <= 2000 and steps[-1].action != step.action:
                steps[-1] = step.model_copy(update={"action": action})
                continue
        steps.append(step)
    return case.model_copy(update={"steps": steps})


def checks(content):
    issues = []
    seen = set()
    for i, step in enumerate(content["steps"], 1):
        action = step["action"].strip()
        expected = step["expected"].strip()
        if _GENERIC.fullmatch(action.rstrip("。.!！")):
            issues.append(f"第 {i} 步缺少具体操作或输入")
        if (_GENERIC.fullmatch(expected.rstrip("。.!！")) and expected not in ("显示成功", "显示失败")) or expected == action:
            issues.append(f"第 {i} 步缺少可观察的预期结果")
        if (action, expected) in seen:
            issues.append(f"第 {i} 步与前面的步骤完全重复，请说明重复次数或动作")
        seen.add((action, expected))
    return issues


def review_issues(content):
    """Flag likely sequencing errors without overwriting the generated evidence."""
    errors = checks(content)
    actions = "；".join(s["action"] for s in content["steps"])
    for match in re.finditer(r"(?:已获得|已获取|已知|已拿到|已生成|已持有)[^，。；\n]{0,16}?"
                             r"(新链接|新地址|新单号|新编号|新版本号)", content["precondition"]):
        resource = match[1]
        if re.search(r"(?:保存|提交|创建|生成).{0,40}" + resource, actions):
            errors.append(f"请核对前置条件：“{resource}”是否应在操作后才取得？")
            break
    if (any(re.search("不保存|不写入|不生效|不覆盖", s["expected"]) for s in content["steps"])
            and not re.search("刷新|重载|重新|再次|回读|核对原|检查原|查看原", actions)):
        errors.append("请补充回读步骤，核对未保存时原数据是否保持不变")
    return errors


def evidence_issues(draft):
    content = draft["content"]
    errors = review_issues(content)
    if joint_outcome_missing(draft["source"], content["steps"]):
        errors.append("预期未包含全部并列结果，请核对拒绝后的状态或不变条件")
    old = draft.get("original", {}).get("steps", [])
    for i, step in enumerate(content["steps"]):
        if i < len(old) and step == old[i]:
            continue
        if not quoted(step["expected"], draft["source"]):
            errors.append(f"第 {i + 1} 步预期未能在需求依据中定位，请复核")
    return errors


def check_batch(cases, previous=()):
    titles = {normalized(row.title) for row in previous}
    scenarios = {scenario(row) for row in previous}
    for case in cases:
        problems = checks(case.model_dump())
        if problems:
            raise ValueError(problems[0])
        if normalized(case.title) in titles or scenario(case) in scenarios:
            raise ValueError("同一需求内存在重复标题或重复操作场景")
        titles.add(normalized(case.title))
        scenarios.add(scenario(case))
