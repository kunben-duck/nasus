"""Opt-in real model verification on synthetic local Ex-Web, separate from offline CI.

Run from the repository root with the personal Python environment. Only model
configuration is read from the regular workspace. All test state is disposable.
"""
import argparse
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Lock
from unittest.mock import patch
from uuid import uuid4

from apps.api.app.personal import (agent_model, agent_service, agent_store, cycle_events,
                                   cycle_quality, cycle_service, storage)
from apps.api.personal_tests import test_p23_exweb as exweb, test_p28_exweb
from apps.api.personal_tests.test_p19_dialogue import BRIEF


def controller():
    path = storage.default_home() / "personal.sqlite3"
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        ref = db.execute("""SELECT coalesce(controller,active.id,analyst)
                            FROM agent_settings LEFT JOIN models active ON active.active=1""").fetchone()[0]
        if not ref:
            raise SystemExit("请先配置个人版主控模型。")
        return ref, agent_service.load_model(db, ref)


def exercise(site, layout, output, model):
    """Record actual model responses separately from browser outcomes and server writes."""
    site.ui.layout = layout
    site.title = "Ex-Web 首问与会话标题 · " + layout
    site.chats.clear()
    for server in (site.api, site.ui, site.answers, site.assets):
        server.calls.clear()
    fixture = site.f
    turns = []
    lock = Lock()
    transport = agent_model.post_chat

    def observe(url, key, body):
        decision = "UI 测试执行主控" in body["messages"][0]["content"]
        if decision:
            payload = body["messages"][1]["content"]
            if any(s in payload for s in ("private-", "127.0.0.1", "法国", "太阳系", "巴黎", "木星",
                                          "http://", "https://")):
                raise AssertionError("意外的页面内容，未发送。")
            view = json.loads(payload)
        response = transport(url, key, body)
        if decision:
            answer = json.loads(response["choices"][0]["message"]["content"])
            allowed = {(a, c["id"]) for c in view["controls"] for a in c["actions"]}
            allowed.update((a, "") for a in view["choices"])
            # Do not record free text or arbitrary fields from the model.
            choice = (answer.get("action"), answer.get("id")) if isinstance(answer, dict) else (None, None)
            if not all(isinstance(v, str) for v in choice) or choice not in allowed:
                choice = ("invalid", "")
            turn = dict(model=response.get("model", model), stream=body["stream"],
                        goal=view["goal"], controls=view["controls"], state=view["state"],
                        hint=view["experience"], recent=view["recent"], feedback=view["feedback"],
                        decision=dict(action=choice[0], id=choice[1]),
                        tokens=response.get("usage", {}).get("total_tokens"))
            with lock:
                turns.append(turn)
        return response

    with patch.object(agent_model, "post_chat", new=observe):
        site.start(login=layout == "blank")
        site.assertTrue(fixture.service.run_next())
    detail = fixture.read()
    run, = detail["runs"]
    report = run["report"]
    with fixture.ws.transaction() as db:
        events = cycle_events.events(db, fixture.id, limit=1000)
        reply = agent_store.detail(db, site.chat_id)["messages"][1]["content"]
    traces = [result.get("ui_decisions", []) for result in run["results"]]
    actions = [turn["decision"]["action"] for turn in turns]
    menus = [path.split("=")[-1] for _, path in site.ui.calls if path.startswith("/config?opened=")]
    stats = dict(model=model, layout=layout, simulated_login=layout == "blank", report=layout + ".md",
                 cycle=detail["id"], run=run["id"], status=detail["status"], actions=actions,
                 ui_tokens=sum(t["tokens"] for t in turns if type(t["tokens"]) is int),
                 hints=sum(bool(t["hint"] or t["state"].get("previous_target")) for t in turns),
                 requirement=detail["delegation"]["requirement"],
                 clarifications=detail["delegation"]["clarification_rounds"],
                 totals={k: report[k] for k in ("passed", "failed", "unverified", "eligible")},
                 steps=sorted(len(r["steps"]) for r in run["results"]), model_turns=turns,
                 trace=traces, menu_opened=menus, new_chats=site.api.calls.count(("POST", "/new")),
                 messages=sum(m == "POST" for m, _ in site.answers.calls),
                 data_received=sorted(site.chats.values()), result_to_chat="通过 2/2" in reply,
                 reports_created=sum(e["kind"] == "report.created" for e in events))
    (output / (layout + ".md")).write_text(cycle_quality.render_report(detail, run), encoding="utf-8")
    (output / (layout + ".json")).write_text(json.dumps(stats, ensure_ascii=False, indent=2) + "\n",
                                            encoding="utf-8")
    print(layout, detail["status"], len(turns), "次 UI 模型决策", flush=True)
    site.assertEqual(stats["requirement"], BRIEF)
    site.assertEqual((stats["clarifications"], stats["reports_created"], stats["steps"]), (0, 1, [6, 8]))
    site.assertEqual((detail["status"], report["passed"], report["eligible"]), ("awaiting_signoff", 2, True))
    site.assertTrue(stats["result_to_chat"])
    site.assertFalse(detail["signature"])
    site.assertEqual(stats["data_received"], [exweb.ORDINARY, exweb.KNOWLEDGE])
    site.assertEqual((stats["new_chats"], stats["messages"]), (2, 2))
    site.assertEqual(Counter(actions), Counter(row["action"] for trace in traces for row in trace))
    site.assertTrue({"composer", "submit", "agent", "option"}.issubset(actions))
    if layout == "blank":
        site.assertEqual(actions.count("ready"), 2)
    else:
        site.assertEqual(menus, ["chats", "chats"])
        site.assertEqual(actions.count("dismiss"), 2)
        site.assertEqual(sum(row["action"] == "new" and row["outcome"] == "selected"
                             for trace in traces for row in trace), 2)
    if layout == "reused":
        site.assertTrue(any(t["hint"] and t["state"].get("previous_target") for t in turns))


def main():
    parser = argparse.ArgumentParser(description="用本机个人版主控模型和本地模拟 Ex-Web 验证 UI 决策，可能计费。")
    parser.add_argument("--live", action="store_true", required=True, help="允许请求已配置的真实模型")
    parser.add_argument("--all-layouts", action="store_true", help="追加菜单换位及模拟登录后空白页测试")
    args = parser.parse_args()
    output = Path("output/playwright/p28") / uuid4().hex
    output.mkdir(parents=True)
    ref, model = controller()
    print("使用已配置的主控模型", model.model, "报告目录", output, flush=True)
    with TemporaryDirectory(prefix="nasus-ui-") as tmp:
        site = exweb.MultiOriginExWeb()
        site.handler = test_p28_exweb.GuidedChat
        site.ui_agent = True
        site.environment = "多服务本地模拟 · Chromium · 真实 " + model.model
        fixture = site.f = exweb.test_delegate_flow.DelegationTests()
        # Deliberately skip the unittest setups. They install the offline provider.
        fixture.ws = storage.Workspace(Path(tmp))
        with fixture.ws.transaction(write=True) as db:
            fixture.pid = storage.project_id(db, "配送")
            db.execute("INSERT INTO models(id,name,url,model,active) VALUES(?,?,?,?,1)",
                       (ref, model.name, model.url, model.model))
        fixture.service = cycle_service.CycleService(fixture.ws)
        site.addCleanup(fixture.service.logins.close)
        try:
            site.set_up_servers()
            exercise(site, "guided", output, model.model)
            if args.all_layouts:
                exercise(site, "reused", output, model.model)
                exercise(site, "blank", output, model.model)
        finally:
            site.doCleanups()


if __name__ == "__main__":
    main()
