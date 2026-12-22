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
    conflict = goal + "\n查询上海的配送范围，页面显示“不可配送”。"
    submit = "点击“新增工单”，在标题输入框输入“设备检修”，点击“提交”"
    approve = "点击“审批通过”"
    workflow = f"{submit}，页面显示“待审批”；{approve}，页面显示“已通过”。"
    if user == {"test": True}:
        result = {"ok": True}
    elif "验收语义一致性" in system and user.get("requirement") == goal:
        if [c["id"] for c in user["acceptance"]] != ["AC-001"]:
            raise AssertionError("The reviewer must receive the pending criterion")
        result = dict(checks=[dict(id="AC-001", verdict="supported", reason="不能缺少提示与显示提示语义一致")])
    elif "验收语义一致性" in system and user.get("requirement") == ui + "\n" + api:
        if [c["id"] for c in user["acceptance"]] != ["AC-002"]:
            raise AssertionError("A verbatim UI criterion must not be rewritten with the API draft")
        result = dict(checks=[dict(id="AC-002", verdict="unsupported", reason="原文要求返回 HTTP 200，草稿却要求不返回。")])
    elif "验收语义一致性" in system and user.get("requirement") == conflict:
        result = dict(checks=[dict(id="AC-001", verdict="clarify", issue_kind="conflict",
                                   reason="同一上海查询要求显示相反的配送状态，应显示哪一种？")])
    elif "需求质量评估" in system and user["requirement"] == ui + "\n" + api:
        # The API draft reverses the expected status. A correction must use
        # this complete source sentence and leave the other criterion intact.
        result = dict(summary="可验证", risks=[], questions=[], criteria=[
            ui, dict(description="GET /availability 不返回 HTTP 200，available = true。", sourceEvidence=[api])])
    elif "需求质量评估" in system and user["requirement"] == conflict:
        result = dict(summary="待核对配送状态", risks=[], questions=[], criteria=[
            dict(description="上海配送范围查询后应显示“可配送”", sourceEvidence=conflict.splitlines())])
    elif "需求质量评估" in system and user["requirement"] == goal:
        result = dict(summary="有业务预期", risks=[], questions=[], criteria=[
            dict(description="上海配送范围查询后，页面不能缺少“可配送”提示", sourceEvidence=["查询上海的配送范围，", "页面显示“可配送”。"])])
    elif "需求质量评估" in system and user["requirement"] == workflow:
        result = dict(summary="有中间状态和最终预期", risks=[], questions=[], criteria=[workflow])
    elif "revisable_ids" in user and user["requirement"] == workflow:
        result = dict(questions=[], points=[dict(title="工单提交与审批", source=workflow)], reuse=[], revisions=[])
    elif "revisable_ids" in user and user["requirement"] == goal:
        repair = user["context"].get("repair") or {}
        title = "上海配送范围查询" if repair.get("stage") == "review" else "配送范围查询"
        result = dict(questions=[], points=[dict(title=title, source=goal)], reuse=[], revisions=[])
    elif "revisable_ids" in user:
        result = dict(questions=[], points=[dict(title="配送查询", source=ui), dict(title="配送接口", source=api)],
                      reuse=[], revisions=[])
    elif "points" in user and user["points"][0]["source"] == goal:
        # Deliberately invent a result once. Only a corrected batch or a new
        # design following explicit review feedback may restore the literal.
        title = user["points"][0]["title"]
        repair = user["context"].get("repair") or {}
        corrected = title == "上海配送范围查询" or repair.get("stage") == "generation"
        case = dict(title=title, precondition="", steps=[
            dict(action="查询上海的配送范围", expected="页面显示“可配送”" if corrected else "页面显示“当日达”")])
        result = dict(items=[dict(number=1, cases=[case])])
    elif "points" in user:
        cases = {
            # The model knows neither the menu nor the tab that exposes the second action.
            workflow: dict(title="工单提交与审批", precondition="", steps=[
                dict(action=submit, expected="页面显示“待审批”"),
                dict(action=approve, expected="页面显示“已通过”")]),
            ui: dict(title="配送查询", precondition="", steps=[
                dict(action="在城市输入框输入“上海”，点击“查询”按钮", expected="页面显示“可配送”")]),
            api: dict(title="配送接口", precondition="", steps=[
                dict(action="GET /availability", expected="HTTP 200，available = true")]),
        }
        result = dict(items=[dict(number=p["number"], cases=[cases[p["source"]]]) for p in user["points"]])
    elif "用例质量复核" in system and user["requirement"] == goal and user["cases"][0]["point"] == "配送范围查询":
        result = dict(summary="测试点标题缺少业务范围", issues=["请在测试点标题中注明上海，保留原查询及完整预期。"])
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
