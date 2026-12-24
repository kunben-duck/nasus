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
                                   cycle_quality, cycle_service, provider, storage)
from apps.api.personal_tests import (test_p23_exweb as exweb, test_p31_exweb as recovery,
                                     test_p36_exweb as p36, test_p43_exweb as p43)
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
            image = isinstance(payload, list)
            if image:
                site.assertTrue(site.ui_vision or site.ui_screenshot)
                site.assertEqual([part["type"] for part in payload], ["text", "image_url"])
                site.assertTrue(payload[1]["image_url"]["url"].startswith("data:image/png;base64,"))
                payload = payload[0]["text"]
            if any(s in payload for s in ("private-", "127.0.0.1", "法国", "太阳系", "巴黎", "木星", "行星", "上次会话",
                                          "http://", "https://")):
                raise AssertionError("意外的页面内容，未发送。")
            view = json.loads(payload)
            if image:
                site.assertEqual(view["goal"], "verify_new")
        try:
            response = transport(url, key, body)
        except provider.ModelError as exc:
            if decision:
                with lock:
                    turns.append(dict(model=model, goal=view["goal"], image_sent=image, result_unknown=exc.unknown,
                                      request_rejected=not exc.unknown, http_status=exc.status,
                                      format_rejected=exc.code == "format_rejected" and exc.status in (400, 422),
                                      max_tokens=body.get("max_tokens"), json_mode=bool(body.get("response_format")),
                                      state=view["state"], hint=[], tokens=None,
                                      decision=dict(action="error", id="")))
            raise
        if decision:
            # This observer must not interrupt the application's own handling
            # of short, empty or malformed replies and its recovery decisions.
            truncated = False
            try:
                part = response["choices"][0]
                truncated = part.get("finish_reason") == "length"
                answer = json.loads(part["message"]["content"])
            except (AttributeError, ValueError, TypeError, KeyError, IndexError, RecursionError):
                answer = None
            allowed = {(a, c["id"]) for c in view["controls"] for a in c["actions"]}
            allowed.update((a, "") for a in view["choices"])
            # Do not record free text or arbitrary fields from the model.
            choice = (answer.get("action"), answer.get("id")) if isinstance(answer, dict) else (None, None)
            if not all(isinstance(v, str) for v in choice) or choice not in allowed:
                choice = ("invalid", "")
            if truncated:
                choice = ("error", "")
            meta = response if isinstance(response, dict) else {}
            usage = meta.get("usage")
            turn = dict(model=meta.get("model", model), stream=body["stream"],
                        truncated=truncated, max_tokens=body.get("max_tokens"), json_mode=bool(body.get("response_format")),
                        goal=view["goal"], controls=view["controls"], state=view["state"],
                        choices=view["choices"], image_sent=image,
                        hint=view["experience"], recent=view["recent"], feedback=view["feedback"],
                        decision=dict(action=choice[0], id=choice[1]),
                        tokens=usage.get("total_tokens") if isinstance(usage, dict) else None)
            with lock:
                turns.append(turn)
        return response

    with patch.object(agent_model, "post_chat", new=observe):
        site.start(login=layout == "blank")
        site.assertTrue(fixture.service.run_next())
    detail = fixture.read()
    run, = detail["runs"]
    report = run["report"]
    if not report:
        d = detail["delegation"]
        # Local diagnostics only. Never serialize the provider response or request.
        diagnostic = dict(status=detail["status"], stage=d["stage"], layout=layout,
                          cycle=detail["id"], run=run["id"], issue=d.get("issue", "")[:240],
                          unknown=bool(d.get("response_unknown")), ui_requests=len(turns),
                          new_chats=site.api.calls.count(("POST", "/new")),
                          messages=sum(m == "POST" for m, _ in site.answers.calls))
        (output / (layout + ".blocked.json")).write_text(
            json.dumps(diagnostic, ensure_ascii=False, indent=2), encoding="utf-8")
        print(layout, "未生成执行报告", detail["status"], "阶段", d["stage"],
              "原因", diagnostic["issue"],
              "澄清轮次", detail["delegation"]["clarification_rounds"], "UI 请求次数", len(turns),
              "新建数", site.api.calls.count(("POST", "/new")),
              "发送数", sum(m == "POST" for m, _ in site.answers.calls), flush=True)
        raise AssertionError("本轮未生成执行报告，不计作验证通过。")
    with fixture.ws.transaction() as db:
        events = cycle_events.events(db, fixture.id, limit=1000)
        reply = agent_store.detail(db, site.chat_id)["messages"][1]["content"]
    traces = [result.get("ui_decisions", []) for result in run["results"]]
    actions = [turn["decision"]["action"] for turn in turns]
    menus = [path.split("=")[-1] for _, path in site.ui.calls if path.startswith("/config?opened=")]
    stats = dict(model=model, layout=layout, simulated_login=layout == "blank", report=layout + ".md",
                 cycle=detail["id"], run=run["id"], status=detail["status"], actions=actions,
                 ui_screenshot=site.ui_screenshot, image_requests=sum(t["image_sent"] for t in turns),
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
    if layout in (*recovery.LAYOUTS, *p36.LAYOUTS, *p43.LAYOUTS):
        stats["browser_events"] = recovery.observed(site)
    if layout in p43.LAYOUTS:
        stats["ui_requests"] = len(turns)
        stats["format_rejections"] = sum(bool(t.get("format_rejected")) for t in turns)
        stats["truncations"] = sum(bool(t.get("truncated")) for t in turns)
        stats["goals"] = dict(Counter(t["goal"] for t in turns))
        stats["preallocated"] = layout == "preassigned"
        stats["assertion_steps"] = [[s["action"] for s in row["steps"][-3:]] for row in run["results"]]
        stats["ui_confirmations"] = [r["action"] for trace in traces for r in trace
                                      if (r["goal"] == "verify_new" or r["action"] == "ready") and r["outcome"] == "selected"]
    (output / (layout + ".md")).write_text(cycle_quality.render_report(detail, run), encoding="utf-8")
    (output / (layout + ".json")).write_text(json.dumps(stats, ensure_ascii=False, indent=2) + "\n",
                                            encoding="utf-8")
    print(layout, detail["status"], len(turns), "次 UI 模型请求", flush=True)
    site.assertEqual(stats["requirement"], BRIEF)
    site.assertEqual((stats["clarifications"], stats["reports_created"], stats["steps"]), (0, 1, [6, 8]))
    site.assertEqual((detail["status"], report["passed"], report["eligible"]), ("awaiting_signoff", 2, True))
    site.assertTrue(stats["result_to_chat"])
    site.assertFalse(detail["signature"])
    site.assertEqual(stats["data_received"], [exweb.ORDINARY, exweb.KNOWLEDGE])
    site.assertEqual((stats["new_chats"], stats["messages"]), (2, 2))
    site.assertEqual(Counter(actions), Counter(row["action"] for trace in traces for row in trace))
    site.assertTrue({"composer", "submit", "agent", "option"}.issubset(actions))
    if layout in (*recovery.LAYOUTS, *p36.LAYOUTS, *p43.LAYOUTS):
        verifier = p43 if layout in p43.LAYOUTS else p36 if layout in p36.LAYOUTS else recovery
        if layout in p43.LAYOUTS:
            rows = [r for trace in traces for r in trace]
            site.assertEqual(Counter((t["goal"], t["decision"]["action"]) for t in turns),
                             Counter((r["goal"], r["action"]) for r in rows))
            site.assertEqual(stats["format_rejections"], sum(r.get("error_code") == "format_rejected" for r in rows))
            site.assertEqual(stats["truncations"], sum(r.get("error_code") == "output_truncated" for r in rows))
            site.assertEqual(stats["assertion_steps"], [["expect_reply", "expect_changed", "expect_text"]] * 2)
        verifier.verify_flow(site, traces)
        # The initial ready page has no before/after click to photograph.
        site.assertEqual(any(t["image_sent"] for t in turns),
                         layout != "start" and (site.ui_vision or site.ui_screenshot))
        if site.ui_screenshot and layout != "start":
            site.assertTrue(all(any(r.get("vision") == "screenshot" and r["action"] in ("proceed", "confirm_fresh")
                                    and r["outcome"] == "selected" for r in trace) for trace in traces),
                            "本机降级可以通过业务测试，但不足以证明模型已使用截图做出有效决策。")
    elif layout == "blank":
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
    cases = parser.add_mutually_exclusive_group()
    cases.add_argument("--all-layouts", action="store_true", help="运行菜单、换位、模拟登录、无标记、延迟重置和延迟标识六轮测试")
    cases.add_argument("--unmarked", action="store_true", help="仅验证无明确会话标记、首问后才分配会话 ID 的页面")
    cases.add_argument("--recovery", nargs="?", const="all", choices=(*p36.LAYOUTS, "all"),
                       help="运行指定首问恢复场景，省略场景名称运行全部六种本地模拟页面")
    cases.add_argument("--generalize", nargs="?", const="all", choices=(*p43.LAYOUTS, "all"),
                       help="验证未知结构、无标题首问与动态标题定位，省略场景名称运行全部本地模拟页面")
    delays = parser.add_mutually_exclusive_group()
    delays.add_argument("--delayed", action="store_true", help="搭配 --unmarked，验证新会话延迟重置")
    delays.add_argument("--late-id", action="store_true", help="搭配 --unmarked，验证首问回复后的标识延迟核验")
    images = parser.add_mutually_exclusive_group()
    images.add_argument("--screenshot", action="store_true", help="搭配 --recovery 或 --generalize，授权发送本地模拟页的脱敏前后对比截图")
    images.add_argument("--vision", action="store_true", help="搭配 --unmarked，授权发送本地模拟页的无文字示意图")
    args = parser.parse_args()
    if args.screenshot and not (args.recovery or args.generalize):
        parser.error("--screenshot 需要搭配 --recovery 或 --generalize")
    if args.vision and not args.unmarked:
        parser.error("--vision 需要搭配 --unmarked")
    if (args.delayed or args.late_id) and not args.unmarked:
        parser.error("--delayed 或 --late-id 需要搭配 --unmarked")
    if args.generalize:
        layouts = p43.LAYOUTS if args.generalize == "all" else (args.generalize,)
    elif args.recovery:
        layouts = p36.LAYOUTS if args.recovery == "all" else (args.recovery,)
    elif args.all_layouts:
        layouts = ("guided", "reused", "blank", *recovery.LAYOUTS)
    elif args.unmarked:
        layout = "unmarked-delayed" if args.delayed else "unmarked"
        layouts = ("unmarked-late-id" if args.late_id else layout,)
    else:
        layouts = ("guided",)
    stage = ("p43" if args.generalize else "p36" if args.recovery else
             "p31" if args.all_layouts or args.unmarked else "p28")
    output = Path("output/playwright") / stage / uuid4().hex
    output.mkdir(parents=True)
    ref, model = controller()
    print("使用已配置的主控模型", model.model, "报告目录", output, flush=True)
    # Recovery layouts test independent fresh starts. Only the experience
    # suite intentionally shares project history between its successive runs.
    for group in ([(layout,) for layout in layouts] if args.recovery or args.generalize else [layouts]):
        run_group(args, group, output, ref, model)


def run_group(args, layouts, output, ref, model):
    with TemporaryDirectory(prefix="nasus-ui-") as tmp:
        site = exweb.MultiOriginExWeb()
        site.handler = (p43.GeneralizedChat if args.generalize else
                        p36.RecoveryChat if args.recovery else recovery.UnmarkedChat)
        site.ui_agent = True
        site.ui_vision = args.vision
        site.ui_screenshot = args.screenshot
        site.ui_controller_id = ref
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
            for layout in layouts:
                exercise(site, layout, output, model.model)
        finally:
            site.doCleanups()


if __name__ == "__main__":
    main()
