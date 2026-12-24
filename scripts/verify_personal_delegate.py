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
    questions = {
        "上海配送查询采用哪类客户的预置数据？": ["企业客户", "个人客户"],
        "上海配送查询采用哪种配送方式的预置数据？": ["标准配送", "加急配送"],
    }
    answers = [choices[0] for choices in questions.values()]
    ui_rule = dict(statement="上海查询应显示“可配送”", evidence=ui.split("，页面")[:1] + ["页面显示“可配送”。"])
    query = "查询后页面显示“地址错误”。"
    explicit = "用户点击“查询”按钮，页面显示“地址错误”。"
    upload = "已有会话仅上传“预算.v2.xlsx”后，原会话标题保持不变。"
    turns = "在“问题”输入框依次发送“你好”、“查一下四季度回款计划”、“按月列出”，回复包含“按月列出”，会话标题发生变化，会话标题长度不超过50个字符。"
    export = "点击“导出”按钮，下载文件“result.csv”。"
    dynamic = [upload, turns, export]
    if "需求质量评估" in system and user["requirement"] == "\n".join(dynamic):
        result = dict(summary="上传、对话和导出", risks=[], questions=[], criteria=dynamic,
                      analysis="p17-private-description", tool_calls=[], metadata=dict(token_count=42), allow_writes=False)
        if "feedback" not in user:
            result["execute_now"] = True
        else:
            assert "$.execute_now" in user["feedback"]
    elif "revisable_ids" in user and turns in user["requirement"]:
        result = dict(questions=[], points=[dict(title="动态验证", source="AC-001")], reuse=[], revisions=[])
    elif "需求质量评估" in system and user["requirement"] == "\n".join([api, explicit, upload]):
        result = dict(summary="三个独立场景", risks=[], questions=[], criteria=[api, explicit, upload],
                      allow_writes=True)
    elif "revisable_ids" in user and upload in user["requirement"]:
        result = dict(questions=[], points=[dict(title="配送接口", source="AC-001")], reuse=[], revisions=[])
    elif "strategy_items" in user and upload in user["requirement"]:
        correcting = "feedback" in user
        ids = [item["id"] for item in user["strategy_items"]]
        assert ids == (["AC-002"] if correcting else ["AC-002", "AC-003"])
        action = "点击“查询”按钮" if correcting else "点击“其他”按钮"
        strategies = [dict(id="AC-002", verdict="designed", reason="核对查询结果", content=dict(
            title="查询配送", precondition="", steps=[dict(action=action, expected="页面显示“地址错误”")]))]
        if not correcting:
            strategies.append(dict(id="AC-003", verdict="unsupported", reason="当前不支持文件上传。"))
        result = dict(strategies=strategies)
    elif "需求质量评估" in system and user["requirement"] == api + "\n" + query:
        result = dict(summary="两个只读场景", risks=[], questions=[], criteria=[api, query])
    elif "revisable_ids" in user and query in user["requirement"]:
        # Omit the query. Only design completion can infer and verify this interaction.
        result = dict(questions=["请提供具体测试步骤。"], points=[dict(title="配送接口", source="AC-001")],
                      reuse=[], revisions=[])
    elif user == {"test": True}:
        result = {"ok": True}
    elif "clarification_items" in user:
        reviews = []
        for item in user["clarification_items"]:
            question = item["question"]
            record = next((row for row in user["decision_memory"]
                           if row["question"] == question and row["status"] == "resolved"), None)
            if record:
                assert record["answer"] == questions[question][0]
                reviews.append(dict(id=item["id"], verdict="history", memory_id=record["id"],
                                    reason="已确认预置数据。", criteria=["AC-001"]))
            else:
                reviews.append(dict(id=item["id"], verdict="missing", reason="缺少预置数据的业务范围。",
                                    options=questions[question], criteria=["AC-001"]))
        result = dict(reviews=reviews)
    elif "targeted_analysis" in user:
        assert user["targeted_analysis"]["affected"] == ["AC-001"]
        assert all(answer in user["requirement"] for answer in answers)
        result = dict(summary="已确认预置数据", risks=[], questions=[], criteria=[ui_rule])
    elif "需求质量评估" in system and user["requirement"].endswith(ui + "\n" + api):
        result = dict(summary="需核对预置数据", risks=[], questions=list(questions), score=99, criteria=[
            ui_rule, dict(statement="配送接口应返回 HTTP 201", evidence=[api])])
    elif "conditions" in user:
        ids = [item["id"] for item in user["conditions"]]
        assert ids == (["AC-001"] if answers[0] in user["requirement"] else ["AC-001", "AC-002"])
        reviews = [dict(id="AC-001", verdict="supported", reason="操作、城市与结果一致。")]
        if "AC-002" in ids:
            reviews.append(dict(id="AC-002", verdict="rewrite", reason="响应状态码应按原文取 200。", evidence=[api]))
        result = dict(reviews=reviews)
    elif "revisable_ids" in user:
        # Reproduce a planner copying a reviewed statement in place of a source quote.
        first, second = user["context"]["reviewed_conditions"]
        assert first["statement"] != ui and "feedback" not in user
        # Deliberately ask again. Both answers must come from this cycle's memory.
        assert all(answer in user["requirement"] for answer in answers)
        result = dict(questions=list(questions), points=[dict(title="配送查询", source=first["statement"]),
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
