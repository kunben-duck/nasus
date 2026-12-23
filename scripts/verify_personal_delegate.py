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
    if user == {"test": True}:
        result = {"ok": True}
    elif "需求质量评估" in system and user["requirement"] == ui + "\n" + api:
        result = dict(summary="可验证", risks=[], questions=[], score=99, criteria=[
            dict(statement="上海查询应显示“可配送”", evidence=ui.split("，页面")[:1] + ["页面显示“可配送”。"]),
            dict(statement="配送接口应返回 HTTP 201", evidence=[api])])
    elif "conditions" in user:
        assert [item["id"] for item in user["conditions"]] == ["AC-001", "AC-002"]
        result = dict(reviews=[
            dict(id="AC-001", verdict="supported", reason="操作、城市与结果一致。"),
            dict(id="AC-002", verdict="rewrite", reason="响应状态码应按原文取 200。", evidence=[api])])
    elif "revisable_ids" in user:
        # Reproduce a planner copying a reviewed statement in place of a source quote.
        first, second = user["context"]["reviewed_conditions"]
        assert first["statement"] != ui and "feedback" not in user
        result = dict(questions=[], points=[dict(title="配送查询", source=first["statement"]),
                                           dict(title="配送接口", source=second["id"])],
                      reuse=[], revisions=[])
    elif "points" in user:
        cases = {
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
