"""Optional, bounded model checks. No browser, user content or operation grants."""
from threading import Lock

from . import cycle_ui_decision as ui, cycle_ui_gateway as gateway, model_logs
from .design import Contract
from .storage import Conflict, one


class Probe(Contract):
    confirm: bool
    image: bool = False


def _sample(image):
    # Exercise the same prompt and decision parser as a real UI state check.
    # The initial pair is deliberately unchanged. An immediate stop is not
    # a successful test of the requested read-only recheck.
    blank = dict(title="missing", messages=False, empty_editor=True, loading=False, blocked=False)
    state = dict(before=blank, after=blank, stable=True, reset_pending=True, new_clicked=True,
                 identity="absent", awaiting_first_send=True, image_mode="diagram" if image else "local",
                 remaining_checks={"recheck": 2}, plan={"objective": "resolve_title"})
    return dict(goal="verify_new", target="", controls=[], choices=["stop", "recheck"], state=state,
                recent=["new"], experience=[], feedback="new_clicked_once", _expected="recheck")


def _diagram():
    from .cycle_ui_vision import Frame, pair

    frame = Frame((256, 192), ((0, 0, 16, 12), None, None, (1, 9, 15, 11)), b"", b"")
    return pair(frame, frame)


def _check_mode(ws, identifier, mode, *, image=False, correction=""):
    label = "合成示意图" if image else "JSON 模式" if mode == "json_mode" else "普通文本"
    feature = "image" if image else mode
    profile = gateway.capabilities(ws, identifier)
    try:
        with model_logs.bind(ws, source="probe", model_id=identifier, role="controller",
                             label="UI 兼容性自检 · " + label):
            ui.decide(ws, identifier, _sample(image), source="probe",
                      diagram=_diagram() if image else None, plain=mode == "plain", correction=correction)
    except ui.InvalidDecision as exc:
        reason, hint = exc.reason, exc.hint
    except gateway.FormatRejected:
        if image:
            return dict(feature=feature, status="unknown", message="携图请求被拒绝使用 JSON 模式，未确认图片能力。")
        return dict(feature=feature, status="rejected", message="网关明确拒绝 JSON 模式。")
    except gateway.ImageRejected:
        if profile.snapshot()["image"] == "rejected":
            return dict(feature=feature, status="rejected", message="网关不支持图片输入，将使用本机画面对比。")
        return dict(feature=feature, status="unknown", message="网关拒绝了测试图，未确认模型是否支持图片。")
    except gateway.Diagnostic as exc:
        if exc.unknown or exc.code != "empty":
            return dict(feature=feature, status="unknown", message=str(exc))
        reason, hint = "empty", "模型未返回决策正文。"
    else:
        return dict(feature=feature, status="accepted",
                    message="接受了示意图并选对动作，未评估图像理解准确率。" if image else "已正确选择复查动作。")

    profile.record(feature, "unstable")
    return dict(feature=feature, status="unstable", code=reason, message=hint)


class UICompatibility:
    def __init__(self, ws):
        self.ws = ws
        self.lock = Lock()
        self.running = set()

    def profiles(self):
        with self.ws.transaction() as db:
            identifiers = [row["id"] for row in db.execute("SELECT id FROM models")]
        return {ref: gateway.capabilities(self.ws, ref).snapshot(full=True) for ref in identifiers}

    def check(self, identifier, command: Probe):
        if not command.confirm:
            raise Conflict("请先确认 UI 兼容性自检可能产生调用费用。")
        with self.ws.transaction() as db:
            one(db, "SELECT id FROM models WHERE id=?", identifier)
        with self.lock:
            if identifier in self.running:
                raise Conflict("该模型正在自检，请稍后查看结果。")
            self.running.add(identifier)
        try:
            results = [_check_mode(self.ws, identifier, "json_mode")]
            if results[-1]["status"] in ("unstable", "rejected"):
                results.append(_check_mode(self.ws, identifier, "plain", correction=results[-1].get("code", "")))
            if command.image and results[-1]["status"] == "accepted":
                results.append(_check_mode(self.ws, identifier, results[-1]["feature"], image=True))
            return dict(profile=gateway.capabilities(self.ws, identifier).snapshot(full=True), results=results)
        finally:
            with self.lock:
                self.running.remove(identifier)
