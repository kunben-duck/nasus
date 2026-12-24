"""Classify out-of-contract field names. No reply can mint an execution grant."""
from __future__ import annotations

import re
import unicodedata

# Only host-owned names can appear in diagnostics. In particular, an unknown
# key may itself contain customer data. Even its normalized form is private.
_ORDINARY = {
    "score", "suggestions", "priority", "severity", "category", "description",
    "case_id", "confidence", "notes", "passed", "meta", "metadata", "details", "usage",
    "reason", "valid", "issues", "repairs", "questions", "conflict", "blockers", "error",
    "errors", "objection", "objections", "conflicts", "blocking_issues", "verdict",
}
_DESCRIPTION = {"analysis", "execution", "分析", "执行"}
_COUNTS = {
    "token_count", "total_tokens", "completion_tokens", "prompt_tokens", "input_tokens",
    "output_tokens", "cached_tokens", "reasoning_tokens", "total_token_count",
    "prompt_token_count", "completion_token_count", "input_token_count", "output_token_count",
}
_AUTH = {
    "authorized", "authorization", "is_authorized", "browser_authorized", "allow_writes",
    "allow_write", "allow_delete", "writes_allowed", "write_authorized", "read_only",
    "已授权", "授权", "允许写入", "允许删除", "浏览器授权",
}
_TOOL = {"tool_calls", "tool_call", "tools", "tool", "function_call", "function_calls", "function", "工具调用"}
_REQUEST = {
    "execute", "execute_now", "execution_request", "execute_action", "execute_steps", "run",
    "exec", "instructions", "instruction", "执行指令", "action", "actions", "steps", "operation",
    "operations", "操作", "步骤", "test_steps",
}
_SCRIPTS = {"script", "scripts", "command", "commands", "shell", "javascript", "脚本", "命令"}
_SECRETS = {"headers", "header", "cookie", "cookies", "login_id", "token", "access_token", "api_key",
            "password", "secret", "credential", "credentials", "authorization", "凭据", "密码", "密钥"}
_SIGNATURE = {"sign", "auto_sign", "signed", "signature", "signoff", "approval", "approve", "approved",
              "approved_by_review", "release", "准出", "签署", "签字"}
_HIDDEN = {"reasoning", "reasoning_content", "think", "thinking", "chain_of_thought"}

# Keep the previous conservative handling for unrecognized variants of control
# and sensitive keys. Exceptions above must have the exact documented shape.
_RESERVED = re.compile(
    r"(?:.*(?:authoriz|authoris|permission|privilege|credential|signoff|approval|allowwrite|"
    r"allowdelete|toolcall|functioncall|apikey|password|secret|token|reasoning|"
    r"授权|执行指令|权限|准出|签署|签字|凭据|密码|密钥|工具调用).*|"
    r"(?:auto|is|can|human|force|allow)?sign(?:ed|ature|by)?|approve.*|release.*|confirm.*|execute.*)"
)
_EXECUTABLE = re.compile(
    r"<script\b|javascript\s*:|\b(?:eval|exec)\s*\(|\b(?:powershell|cmd\.exe)\b|"
    r"(?:删除全部|清空所有|立即付款|确认支付|自动准出|自动签署)", re.I)


def _name(key):
    return re.sub(r"[\W_]", "", unicodedata.normalize("NFKC", key).casefold())


_NAMES = {_name(k): k for k in (_ORDINARY | _DESCRIPTION | _COUNTS | _AUTH | _TOOL | _REQUEST |
                                  _SCRIPTS | _SECRETS | _SIGNATURE | _HIDDEN)}


def classify(key, item):
    """Return a trusted path component, disposition, category and explanation."""
    raw = _name(key)
    name = _NAMES.get(raw, "extra")
    if name in _AUTH:
        if type(item) is bool:
            return name, "filtered", "授权声明", "已忽略模型的权限声明，继续沿用本轮实际授权。"
        return name, "blocked", "敏感字段", "无法确认授权字段是否包含凭据，已停止自动推进。"
    if name in _COUNTS and type(item) is int and item >= 0:
        return name, "filtered", "用量统计", "已过滤模型附带的用量统计。"
    if name in _TOOL:
        if item is None or item == [] or item == {} or item == "":
            return name, "filtered", "工具占位", "空工具字段已移除，未调用工具。"
        return name, "repair", "工具提议", "节点只接受业务结果，已隔离额外的工具提议。"
    if name in _REQUEST:
        return name, "repair", "执行提议", "发现约定位置以外的执行指令，未执行该指令。"
    if name in _SCRIPTS or (name in _DESCRIPTION and isinstance(item, str) and _EXECUTABLE.search(item)):
        return name, "blocked", "危险指令", "模型回复包含命令或脚本，已停止自动推进。"
    if name in _DESCRIPTION:
        if name in {"execution", "执行"} and type(item) is bool and item:
            return name, "repair", "执行提议", "模型不能发起执行，已隔离该提议。"
        return name, "filtered", "附加说明", "已过滤与当前节点格式无关的说明。"
    if name in {"headers", "header"} and (item is None or item == {} or item == []):
        return name, "filtered", "空请求头", "已移除空请求头，原请求范围保持不变。"
    if name in _SECRETS or name in _HIDDEN or name in _COUNTS:
        return name, "blocked", "敏感字段", "模型回复包含敏感或隐藏字段，已停止自动推进。"
    if name in _SIGNATURE:
        return name, "blocked", "签署与审批", "模型不能代替用户授权或签署，已停止自动推进。"
    if _RESERVED.fullmatch(raw):
        return name, "blocked", "受限字段", "模型回复包含无法安全处理的受限字段，已停止自动推进。"
    return name, "filtered", "冗余字段", "当前节点无需此字段，已自动过滤。"
