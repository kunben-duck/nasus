"""Public login diagnostics. Page strings, callbacks and provider errors never enter the record."""
from __future__ import annotations

_MESSAGES = {
    "login_required": "无法核实本次登录，请检查专用窗口。",
    "window_closed": "专用窗口已关闭或浏览器已退出，请重新打开窗口并登录。",
    "window_changed": "原登录授权已更换，请核对当前专用窗口并重新授权。",
    "not_confirmed": "专用窗口尚未确认登录，请在业务页确认。",
    "extra_tabs": "专用窗口存在其他标签页，请关闭多余标签页并回到原业务页。",
    "tab_changed": "专用标签页已离开待命状态，未接管当前页面。",
    "login_route": "页面仍在认证流程中，请在原窗口完成登录并返回业务页。",
    "off_origin": "主页面尚未返回已授权的业务站点，已停止操作和画面记录。",
    "login_form": "页面仍显示登录或验证码表单，请在原窗口完成验证。",
    "login_prompt": "页面仍提示需要登录或认证已过期，请核对原窗口。",
    "document_denied": "业务主页面拒绝访问，请核对登录状态和访问权限。",
    "request_denied": "同源接口拒绝访问，未取得足够的业务页面证据。",
    "request_login": "同源接口转入认证流程，已暂停操作。",
    "operation_denied": "操作期间同源接口拒绝访问，未自动重试。",
    "probe_failed": "多次检查仍无法确认页面状态，请核对专用窗口。",
    "park_failed": "专用标签页未能安全返回待命页，请核对原窗口。",
    "sso_return_mismatch": "统一认证后没有返回原业务入口，未在其他页面继续操作。",
    "sso_checking": "正在等待页面自行完成认证并复核业务状态，暂不操作页面。",
    "sso_recovered": "已复核业务页和登录状态，沿用原授权继续。",
    "background_denial": "初始只读请求被拒绝，复核后对话区仍可用，继续观察登录状态。",
    "login_label": "页面含登录入口，已核实对话区可用且没有认证表单。",
    "http_denied": "授权接口拒绝访问，请核对登录状态和接口权限。",
    "http_login": "授权接口出现重定向或登录页面，请在专用窗口核对登录。",
    "navigation_failed": "页面加载或切换中断，未重复发起业务请求。",
}
_PHASES = {"open", "prepare", "action", "idle", "http", "confirm"}


def diagnostic(code="login_required", *, phase="idle", step=None, status=None, write_uncertain=None, **_):
    if type(code) is not str or code not in _MESSAGES:
        code = "login_required"
    if type(phase) is not str or phase not in _PHASES:
        phase = "idle"
    item = dict(code=code, phase=phase, message=_MESSAGES[code])
    if type(step) is int and 0 < step <= 10000:
        item["step"] = step
    if type(status) is int and 100 <= status <= 599:
        item["status"] = status
    if type(write_uncertain) is bool:
        item["write_uncertain"] = write_uncertain
    return item


class LoginRequired(Exception):
    """Only safe, locally defined status information can cross browser and worker boundaries."""

    def __init__(self, code="login_required", **context):
        self.diagnostic = diagnostic(code, **context)
        super().__init__(self.diagnostic["message"])
