"""Trusted, lazily loaded capabilities for personal test cycles."""
from __future__ import annotations

from dataclasses import dataclass
from importlib import import_module
from types import MappingProxyType

from .storage import Conflict, one


@dataclass(frozen=True, slots=True)
class Skill:
    id: str
    name: str
    description: str
    _entry: str
    required: bool = True
    permissions: frozenset[str] = frozenset({"project"})
    version: str = "1.0.0"


# Only entries in this module can name code. Project preferences and the
# persisted cycle snapshot contain no module paths, instructions or grants.
_BUILTINS = (
    Skill("requirement-analysis", "需求分析", "提取验收条件，识别风险和需要澄清的业务规则。", "delegate_flow._analysis"),
    Skill("test-planning", "测试规划", "设计测试点，核对可复用的已确认用例。", "delegate_flow._planning"),
    Skill("case-generation", "用例生成", "按测试点分批生成操作步骤和预期结果。", "delegate_flow._generation"),
    Skill("coverage-check", "覆盖复核", "逐项核对验收条件、断言和原文依据。", "delegate_flow._review"),
    Skill("plan-validation", "执行计划核验", "执行前核验步骤、数据和授权范围。", "delegate_flow._compile"),
    Skill("evidence-review", "证据复核", "对照授权计划核验步骤证据，区分断言失败与未验证。", "cycle_quality._result"),
    Skill("defect-analysis", "缺陷分析", "根据实际断言结果跟踪缺陷与复测状态。", "cycle_quality.reconcile"),
    Skill("test-report", "测试报告", "汇总本轮通过、失败、未验证项和准出依据。", "cycle_quality.make_report"),
    Skill("history-search", "历史用例检索", "在本项目中查找与需求相关的已确认用例。",
          "delegate_scope._history", required=False),
    Skill("code-analysis", "代码影响分析", "在本轮授权后参考项目代码画像和变更摘要。",
          "delegate_scope._code", required=False, permissions=frozenset({"code"})),
    Skill("case-repair", "用例修正", "定位生成缺陷，修正受影响的用例并重新复核。",
          "delegate_repair.target", required=False),
    Skill("ui-automation", "浏览器自动化", "按已授权的页面步骤操作控件并核验预期。",
          "controller_actions.run_ui", required=False, permissions=frozenset({"browser"})),
    Skill("api-testing", "接口测试", "向已授权的测试入口发出请求并核验响应。",
          "controller_actions.run_http", required=False, permissions=frozenset({"http"})),
    Skill("parallel-review", "并行评审", "在本轮授权后从多个角度复核执行结果。",
          "cycle_execution._review", required=False, permissions=frozenset({"review"})),
)
_BY_ID = MappingProxyType({skill.id: skill for skill in _BUILTINS})


def _lookup(skill_id: str) -> Skill:
    if not isinstance(skill_id, str) or skill_id not in _BY_ID:
        raise Conflict("未找到该内置技能，请刷新后重试。")
    return _BY_ID[skill_id]


def snapshot(db, project: str) -> dict[str, str]:
    """Pin enabled versions when a new cycle is authorized."""
    one(db, "SELECT id FROM projects WHERE id=?", project)
    disabled = {row[0] for row in db.execute(
        "SELECT skill_id FROM disabled_skills WHERE project_id=?", (project,))}
    return {s.id: s.version for s in _BUILTINS if s.required or s.id not in disabled}


def _describe(skill: Skill, enabled: bool) -> dict:
    return dict(id=skill.id, name=skill.name, description=skill.description, version=skill.version,
                required=skill.required, permissions=sorted(skill.permissions), enabled=enabled)


def discover(db, project: str) -> list[dict]:
    enabled = snapshot(db, project)
    return [_describe(s, s.id in enabled) for s in _BUILTINS]


def configure(db, project: str, skill_id: str, *, version: str, enabled: bool) -> dict:
    one(db, "SELECT id FROM projects WHERE id=?", project)
    skill = _lookup(skill_id)
    if version != skill.version:
        raise Conflict("技能版本已变更，请刷新后重试。")
    if enabled:
        db.execute("DELETE FROM disabled_skills WHERE project_id=? AND skill_id=?", (project, skill_id))
    elif skill.required:
        raise Conflict(f"「{skill.name}」是全程测试的核心技能，无法停用。")
    else:
        db.execute("INSERT INTO disabled_skills(project_id,skill_id) VALUES(?,?) ON CONFLICT DO NOTHING",
                   (project, skill_id))
    return _describe(skill, enabled)


def require(snapshot: dict[str, str], skill_id: str, *, grants: set[str]) -> Skill:
    """A pinned skill is available only with the caller's current grants."""
    skill = _lookup(skill_id)
    if not isinstance(snapshot, dict) or skill_id not in snapshot:
        raise Conflict(f"本轮未启用「{skill.name}」，请核对项目技能设置并重新授权测试。")
    if snapshot[skill_id] != skill.version:
        raise Conflict(f"「{skill.name}」版本已变更，请重新授权测试。")
    if not isinstance(grants, (set, frozenset)) or not skill.permissions <= grants:
        raise Conflict(f"本轮缺少「{skill.name}」所需的授权。")
    return skill


def invoke(snapshot, skill_id, *args, grants, **kwargs):
    skill = require(snapshot, skill_id, grants=grants)
    module, function = skill._entry.split(".")
    try:
        handler = getattr(import_module("." + module, __package__), function)
    except (ImportError, AttributeError):
        raise Conflict(f"无法加载内置技能「{skill.name}」，请检查个人版安装是否完整。") from None
    return handler(*args, **kwargs)
