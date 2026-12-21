"""Declarative, same-origin browser plans shared by scheduling, execution and reporting."""
from __future__ import annotations

import re
from typing import Literal, Self

from pydantic import Field, model_validator

from . import cycle_runner
from .design import Contract

LABELS = {
    "open": "打开页面", "click": "点击", "fill": "填写", "select": "选择",
    "check": "勾选", "uncheck": "取消勾选", "expect_visible": "检查元素可见",
    "expect_text": "检查包含文本", "expect_value": "检查控件值", "expect_url": "检查页面路径",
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
        return step["path"].split("?", 1)[0]
    return step["selector"]


def browser_case(case: dict) -> bool:
    return case["steps"][0]["method"] == "UI"
