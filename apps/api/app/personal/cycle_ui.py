"""Declarative, same-origin browser plans shared by scheduling, execution and reporting."""
from __future__ import annotations

import re
from typing import Literal, Self
from urllib.parse import urlsplit

from pydantic import Field, model_validator

from . import cycle_business, cycle_intent, cycle_runner
from .design import Contract

LABELS = {
    "open": "打开页面", "click": "点击", "fill": "填写", "select": "选择",
    "check": "勾选", "uncheck": "取消勾选", "expect_visible": "检查元素可见",
    "expect_text": "检查包含文本", "expect_value": "检查控件值", "expect_url": "检查页面路径",
    "expect_hidden": "检查元素隐藏", "expect_enabled": "检查控件可用", "expect_disabled": "检查控件禁用",
    "upload": "上传测试文件", "download": "下载文件", "expect_download": "核对下载文件",
    "capture": "记录操作前状态", "expect_changed": "检查内容已变化", "expect_unchanged": "检查内容保持不变",
    "expect_title": "核对完整标题", "expect_length": "核对字符数上限",
    "expect_topic": "核对首问回复时的标题主题",
    "send": "发送消息并等待回复", "expect_reply": "核对最新回复",
    "drag": "拖动", "press": "按键",
    "expect_checked": "检查已勾选", "expect_unchecked": "检查未勾选",
}
_VALUES = {"fill", "select", "expect_value", "expect_text"}
_PATHS = {"open", "expect_url"}


class UiStep(Contract):
    method: Literal["UI"]
    action: Literal["open", "click", "fill", "select", "check", "uncheck",
                    "expect_visible", "expect_text", "expect_value", "expect_url"]
    path: str = Field(default="", max_length=2048)
    selector: str = Field(default="", max_length=300)
    value: str = Field(default="", max_length=500)

    @model_validator(mode="after")
    def valid(self) -> Self:
        if self.action in _PATHS:
            cycle_runner.validate_path(self.path)
            if self.selector or (self.action == "expect_url" and "?" in self.path):
                raise ValueError("打开页面和路径断言只需要相对路径，路径断言不含查询参数。")
        else:
            if (self.path or not self.selector.strip() or ">>" in self.selector
                    or re.match(r"^\s*[\w-]+\s*=", self.selector)
                    or any(ord(ch) < 32 for ch in self.selector)):
                raise ValueError("请使用单一 CSS 选择器。")
            if re.search(r"password|passcode|one-time-code|密码|验证码", self.selector, re.IGNORECASE):
                raise ValueError("请勿在计划中配置密码或验证码字段。")
            cycle_runner._check_input(self.selector)
        if self.action in _VALUES:
            if "value" not in self.model_fields_set or (
                    self.action in ("select", "expect_text") and not self.value.strip()):
                raise ValueError("请提供操作值或断言内容。")
            cycle_runner._check_input(self.value)
        elif self.value:
            raise ValueError("此操作无需填写值。")
        return self


def validate_plan(steps: list[dict]) -> list[UiStep]:
    if not 2 <= len(steps) <= 24:
        raise ValueError("每条浏览器用例需要 2 至 24 步。")
    plan = [UiStep.model_validate(step) for step in steps]
    if plan[0].action != "open" or not plan[-1].action.startswith("expect_"):
        raise ValueError("浏览器用例必须从打开页面开始，最后一步必须是断言。")
    return plan


def logical_path(step: dict) -> str:
    """Only the target of an operation is retained in the event and report."""
    if step["action"] in _PATHS:
        route, _, fragment = step["path"].partition("#")
        return route.split("?", 1)[0] + ("#" + fragment.split("?", 1)[0] if fragment else "")
    return step["selector"] or "页面"


def browser_case(case: dict) -> bool:
    return bool(case.get("auto_ui") or (case["steps"] and case["steps"][0]["method"] == "UI"))


def entry_url(url: str) -> tuple[str, str]:
    """Keep a full application entry path (including hash routing) separate from its origin."""
    url = url.strip()
    if not url or any(ch.isspace() or ord(ch) < 32 or ch == "\\" for ch in url):
        raise ValueError
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.netloc or "@" in parts.netloc:
        raise ValueError
    netloc = parts.netloc
    if parts.hostname == "localhost" and parts.port:
        netloc = f"127.0.0.1:{parts.port}"
    origin = cycle_runner.validate_origin(f"{parts.scheme}://{netloc}")
    path = cycle_runner.validate_path((parts.path or "/") + ("?" + parts.query if parts.query else ""))
    if parts.fragment:
        # Hash routers run inside the page. Retain only a local route, never credentials.
        cycle_runner.validate_path(parts.fragment)
        path += "#" + parts.fragment
    return origin, path


class Intent(Contract):
    """Internal actions have semantic names and cannot be submitted as manual steps."""
    method: Literal["UI"]
    action: str
    auto: Literal[True]
    source_step: int = Field(ge=0, le=16)
    selector: str = Field(max_length=300)
    value: str = Field(max_length=500)
    path: str = Field(max_length=2048)


def check_coverage(steps: list[dict], content: dict, entry: str) -> list[Intent]:
    """Every source step must end in observed evidence; opening the URL alone proves nothing."""
    if not 2 <= len(steps) <= 48:
        raise ValueError("自动操作需要 2 至 48 步。")
    plan = [Intent.model_validate(step) for step in steps]
    first = plan[0]
    if first.action != "open" or first.path != entry or first.source_step != 0:
        raise ValueError("未从被测系统入口开始。")
    last, checked = 0, True
    for step in plan:
        if step.action not in LABELS:
            raise ValueError("不支持该操作。")
        if step.action in _PATHS:
            path, _, route = step.path.partition("#")
            cycle_runner.validate_path(path)
            if route:
                cycle_runner.validate_path(route)
        if step is first:
            continue
        if step.source_step == last + 1 and checked:
            last, checked = step.source_step, False
        if not last or step.source_step != last or (checked and not step.action.startswith("expect_")):
            raise ValueError("操作或断言未按用例顺序完整覆盖。")
        checked = step.action.startswith("expect_")
    if last != len(content["steps"]) or not checked:
        raise ValueError("存在未验证的用例步骤。")
    # Rebind the entire sequence at execution too. Substituting a click for an upload,
    # removing a baseline, or reordering turns must never bypass admission checks.
    if cycle_business.dynamic(plan) or any(
            cycle_business.relevant(s.get("action", "") + "，" + s.get("expected", "")) for s in content["steps"]):
        cycle_intent.validate(content, entry, steps[1:])
        if first.selector or first.value:
            raise ValueError("授权入口不能包含操作值。")
    return plan
