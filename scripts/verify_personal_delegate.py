"""Test process only. Use the real nasus launcher with deterministic offline model replies."""
from __future__ import annotations

import json
from pathlib import Path
import sys
from unittest.mock import patch

from apps.api.app.personal import provider
from apps.api.app.personal.launcher import main


def respond(url, key, body, *, on_delta=None):
    if url.host != "model.invalid" or body["model"] != "offline-delivery" or body.get("tools"):
        raise AssertionError("Unexpected external request in offline test")
    system = body["messages"][0]["content"]
    user = json.loads(body["messages"][1]["content"])
    ui = "在城市输入框输入“上海”，点击“查询”按钮，页面显示“可配送”。"
    api = "GET /availability 返回 HTTP 200，available = true。"
    goal = "查询上海的配送范围，页面显示“可配送”。"
    submit = "点击“新增工单”，在标题输入框输入“设备检修”，点击“提交”"
    approve = "点击“审批通过”"
    workflow = f"{submit}，页面显示“待审批”；{approve}，页面显示“已通过”。"
    if user == {"test": True}:
        result = {"ok": True}
    elif "需求质量评估" in system and user["requirement"] == ui + "\n" + api:
        result = dict(summary="可验证", risks=[], questions=[], criteria=[ui, api])
    elif "需求质量评估" in system and user["requirement"] == goal:
        result = dict(summary="有业务预期", risks=[], questions=[], criteria=[goal])
    elif "需求质量评估" in system and user["requirement"] == workflow:
        result = dict(summary="有中间状态和最终预期", risks=[], questions=[], criteria=[workflow])
    elif "revisable_ids" in user and user["requirement"] == workflow:
        result = dict(questions=[], points=[dict(title="工单提交与审批", source=workflow)], reuse=[], revisions=[])
    elif "revisable_ids" in user and user["requirement"] == goal:
        result = dict(questions=[], points=[dict(title="配送范围查询", source=goal)], reuse=[], revisions=[])
    elif "revisable_ids" in user:
        result = dict(questions=[], points=[dict(title="配送查询", source=ui), dict(title="配送接口", source=api)],
                      reuse=[], revisions=[])
    elif "points" in user:
        cases = {
            # The model knows neither the menu nor the tab that exposes the second action.
            workflow: dict(title="工单提交与审批", precondition="", steps=[
                dict(action=submit, expected="页面显示“待审批”"),
                dict(action=approve, expected="页面显示“已通过”")]),
            # Supply neither navigation instructions nor the names of controls.
            goal: dict(title="配送范围查询", precondition="", steps=[
                dict(action="查询上海的配送范围", expected="页面显示“可配送”")]),
            ui: dict(title="配送查询", precondition="", steps=[
                dict(action="在城市输入框输入“上海”，点击“查询”按钮", expected="页面显示“可配送”")]),
            api: dict(title="配送接口", precondition="", steps=[
                dict(action="GET /availability", expected="HTTP 200，available = true")]),
        }
        result = dict(items=[dict(number=p["number"], cases=[cases[p["source"]]]) for p in user["points"]])
    elif "用例质量复核" in system:
        result = dict(summary="覆盖完整", issues=[])
    else:
        raise AssertionError("Unexpected offline model request")
    text = json.dumps(result, ensure_ascii=False)
    if on_delta:
        on_delta(text)
    return {"choices": [{"message": {"role": "assistant", "content": text}, "finish_reason": "stop"}]}


if __name__ == "__main__":
    # Never use the normal data directory or a real model/keychain.
    home = Path(sys.argv[1]).resolve()
    if not home.name.startswith("nasus UI 验收-") or any(home.iterdir()):
        raise SystemExit("This check requires its own empty temporary workspace.")
    sys.argv[1:] = ["--data-dir", str(home), "--port", "0", "--no-browser", "--no-tray"]
    with (patch.object(provider, "post_chat", side_effect=respond),
          patch.object(provider, "save_key", return_value=None),
          patch.object(provider, "read_key", side_effect=AssertionError("Unexpected credential lookup"))):
        main()
