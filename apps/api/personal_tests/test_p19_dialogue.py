"""Verify complete first-turn requirements through the ordinary cycle service."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from threading import Thread
import unittest
from unittest.mock import patch
from uuid import uuid4

from apps.api.app.personal import (agent_service, agent_store, cycle_execution, cycle_store,
                                   delegate_acceptance, delegate_coverage,
                                   delegate_dialogue, delegate_scope, delegate_store)
from apps.api.app.personal.storage import new_id
from apps.api.personal_tests import test_delegate_flow, test_p18_grant

FIRST = '发送“法国的首都是哪座城市？请只回答中文城市名”，回复包含“巴黎”，会话标题发生变化，会话标题包含“法国”。'
SECOND = '点击“Agent”按钮，点击“知识问答”，发送“太阳系中最大的行星是哪一颗？请只回答中文名称”，回复包含“木星”，会话标题发生变化，会话标题包含“行星”。'
BRIEF = ('用户在 Ex-Web 中可以通过普通对话或选择知识问答 Agent 发起提问，系统应正确响应用户的问题，'
         '并根据首次提问的内容自动生成会话标题。\n\n场景一：普通对话\n' + FIRST + '\n\n场景二：知识问答\n' + SECOND)
SPLIT = FIRST.replace('，', '。\n') + '\n' + SECOND.replace('，', '。\n')


class ChatPage(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def reply(self, text):
        data = text.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.reply("""<!doctype html><meta charset=utf-8><link rel=icon href="data:,">
          <main data-chat-id="previous">
          <button id=create>新建对话</button><h1 class=chat-title>上次会话</h1>
          <textarea id=query aria-label=问题></textarea><button id=send>发送</button>
          <button id=agent aria-label=Agent>Agent</button>
          <button hidden id=choice aria-pressed=false>知识问答</button><section id=answer></section>
          </main><script>
          const pane=document.querySelector("main"), title=document.querySelector("h1");
          create.onclick=async()=>{
            pane.dataset.chatId=await (await fetch("/new",{method:"POST"})).text();
            title.textContent="新对话";
          };
          agent.onclick=()=>choice.hidden=false;
          choice.onclick=()=>{
            if (location.pathname==="/refused") return;
            choice.setAttribute("aria-pressed","true");agent.textContent="知识问答";
          };
          send.onclick=async()=>{
            const req=await fetch("/ask/"+pane.dataset.chatId+"/"+choice.getAttribute("aria-pressed"),
              {method:"POST",body:query.value});
            const [text, summary]=(await req.text()).split("|");
            const node=document.createElement("div");
            node.dataset.role="assistant"; node.textContent=text; answer.append(node);
            setTimeout(()=>title.textContent=summary,300);
          };
          </script>""")

    def do_POST(self):
        payload = self.rfile.read(int(self.headers.get("Content-Length", 0))).decode()
        if self.path == "/new":
            key = uuid4().hex
            self.server.chats[key] = []
            self.reply(key)
            return
        _, route, key, agent = self.path.split("/")
        if route != "ask" or key not in self.server.chats:
            self.send_error(404)
            return
        self.server.chats[key].append((agent, payload))
        if agent == 'true' and '太阳系' in payload:
            self.reply("木星|太阳系最大的行星")
        elif agent == 'false' and '法国' in payload:
            self.reply("巴黎|法国首都查询")
        else:
            self.reply("模式或问题不匹配|未知主题")


@contextmanager
def site():
    with ThreadingHTTPServer(("127.0.0.1", 0), ChatPage) as server:
        server.chats = {}
        worker = Thread(target=server.serve_forever, args=(0.03,), daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/chat", server.chats
        finally:
            server.shutdown()
            worker.join()


def cycle(brief):
    return dict(authorized=True, allow_writes=True, browser_authorized=True, prepare_sessions=True,
                entry_path="/chat", delegation=dict(p6=True, requirement=brief, answers=[]))


class Dialogue(unittest.TestCase):
    def test_all_or_nothing(self):
        for field in ("authorized", "allow_writes", "browser_authorized", "prepare_sessions"):
            self.assertFalse(delegate_dialogue.contract(dict(cycle(BRIEF), **{field: False})))
        for text in ("仅供参考\n" + FIRST, "禁止发送。\n" + FIRST, FIRST + "\n" + FIRST,
                     FIRST + "\n禁止在此环境操作。", "示例：\n" + FIRST, "场景一：知识问答\n" + FIRST,
                     "已有会话，" + FIRST, FIRST + "\n请核对颜色。", FIRST + "\n第二个场景依赖第一个场景。",
                     FIRST.replace("发送", "不要发送"), "前置条件\n已有订单。\n\n" + FIRST,
                     "初始标题为“真实业务数据”。\n" + FIRST, FIRST.replace("发送", "重复发送"),
                     FIRST.replace("巴黎", "香港") + "\n" + FIRST,
                     FIRST.replace("发送", "提问") + "\n" + FIRST):
            with self.subTest(text=text):
                self.assertFalse(delegate_dialogue.contract(cycle(text)))
        extra = cycle(BRIEF)
        extra["delegation"]["answers"] = ["普通对话条件已变更。"]
        self.assertFalse(delegate_dialogue.contract(extra))

    def test_complete_contract_is_grounded(self):
        for text in (BRIEF, FIRST + "\n" + SECOND, SPLIT, "场景一：" + FIRST + "\n场景二：" + SECOND,
                     BRIEF.replace("知识问答", "内部文档").replace("法国", "日本").replace("巴黎", "东京"),
                     "每条验收条件都从独立的新对话开始，默认标题为“新对话”。\n\n验收条件1：" + FIRST +
                     "\n验收条件2：" + SECOND):
            with self.subTest(brief=text):
                rows = delegate_dialogue.contract(cycle(text))
                self.assertEqual(len(rows), 2)
                rules = [r["source"] for r in rows]
                self.assertTrue(all(r in text for r in rules))
                self.assertEqual(delegate_coverage.checklist(text, rules), rules)
                self.assertTrue(all(delegate_coverage.links(rules, rows)))

    def test_five_model_fragments_collapse_into_two_turns_without_dropping_a_peer(self):
        api = 'GET /version 返回 HTTP 200。'
        parts = [FIRST.split("，")[0], FIRST.split("，")[1], SECOND.split("，")[0],
                 SECOND.split("，")[2], "会话标题发生变化"]
        rules = delegate_coverage.checklist(BRIEF + "\n" + api, parts + [api])
        self.assertEqual(rules, [api, FIRST, SECOND])

    def test_supplemental_grant_regroups_a_prior_five_item_stop(self):
        self._resume_prior_stop("planning", prepare_sessions=False)

    def test_grant_after_admission_stop_reviews_the_regrouped_cases_anew(self):
        self._resume_prior_stop("admission", prepare_sessions=False)

    def test_retry_with_existing_grants_reassesses_a_prior_five_item_stop(self):
        self._resume_prior_stop("review", prepare_sessions=True)

    def _resume_prior_stop(self, stage, prepare_sessions):
        grant = test_p18_grant.GrantFlow()
        self.addCleanup(grant.doCleanups)
        grant.setUp()
        f = grant.f
        with f.ws.transaction(write=True) as db:
            db.execute("UPDATE designs SET requirement=? WHERE id='req'", (BRIEF,))
        f.start(allow_writes=True, prepare_sessions=prepare_sessions)
        with f.ws.transaction(write=True) as db:
            old = cycle_store.get(db, f.pid, f.id)
            d = old["delegation"]
            fragments = [FIRST.split("，")[0], FIRST.split("，")[1], SECOND.split("，")[0],
                         SECOND.split("，")[2], "会话标题发生变化"]
            cards, _ = delegate_acceptance.prepare(BRIEF, fragments, [], retry=True)
            scenes = [dict(id=x["id"], rule=x["statement"], status="blocked", code="shared_target",
                           reason="未能独立核验", suggestion="", depends_on=[]) for x in cards]
            d.update(criteria=fragments, acceptance=cards, scenarios=scenes, stage=stage, p7=True)
            old["_work"].update(context=delegate_scope.context(db, f.pid, BRIEF, False), design_stop="5 项受限")
            delegate_store.block(db, old, "5 项受限")
            cycle_store.save(db, old)
        stopped = f.read()
        self.assertEqual(stopped["preparation_report"]["direct"], 5)
        if prepare_sessions:
            f.action("retry")
        else:
            grant.authorize(stopped)
        with patch.object(cycle_execution, "execute") as execute:
            self.assertTrue(f.service.run_next())
            self.assertEqual(execute.call_count, 1, f.read()["delegation"])
        current = f.read()
        self.assertFalse(current["preparation_report"]["current"])
        self.assertEqual(current["runs"][0]["id"], stopped["runs"][0]["id"])
        self.assertEqual(current["delegation"]["criteria"], [FIRST, SECOND])
        self.assertEqual(len(current["cases"]), 2)
        self.assertEqual(f.calls, ["review"])

    def test_second_invalid_expectation_switches_to_exact_source(self):
        grant = test_p18_grant.GrantFlow()
        self.addCleanup(grant.doCleanups)
        grant.setUp()
        bad = dict(id="AC-002", verdict="designed", reason="验证结果", content=dict(
            title="查询", precondition="", steps=[dict(action="点击“查询”按钮", expected="页面显示“改写结果”")]))
        grant.plan.rules[1] = "用户点击“查询”按钮，页面显示“就绪”。"
        grant.plan.design = lambda user: [bad]
        with patch.object(cycle_execution, "execute") as execute:
            grant.plan.start()
            self.assertTrue(grant.f.service.run_next())
            self.assertEqual(execute.call_count, 1, grant.f.read()["delegation"])
        state = grant.f.read()
        self.assertEqual(len(grant.plan.proposals), 2)
        recovered = next(s for s in state["delegation"]["strategies"] if s["id"] == "AC-002")
        self.assertEqual((recovered["source"], recovered["expected"]), ("local", "页面显示“就绪”"))
        self.assertEqual(grant.f.calls[-1], "review")

    def start(self, text, url):
        f = test_delegate_flow.DelegationTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        with f.ws.transaction(write=True) as db:
            db.execute("UPDATE designs SET requirement=? WHERE id='req'", (text,))
        f.start(url=url, allow_writes=True, prepare_sessions=True)
        return f

    def test_preparation_and_review(self):
        for text in (BRIEF, SPLIT, "前置条件\n两个场景各使用一个独立的新会话，初始标题为“新对话”。\n\n" +
                     FIRST + "\n" + SECOND):
            with self.subTest(brief=text), patch.object(cycle_execution, "execute") as execute:
                f = self.start(text, "http://127.0.0.1:8181/chat")
                self.assertTrue(f.service.run_next())
                self.assertEqual(execute.call_count, 1, f.read()["delegation"])
                self.assertEqual(f.calls, ["review"])
                c = execute.call_args.args[1]
                self.assertTrue(delegate_acceptance.valid(c["delegation"]))
                self.assertEqual(c["delegation"]["questions"], [])
                self.assertEqual([len(x["steps"]) for x in c["cases"]], [6, 8])
                self.assertEqual([x["environment"]["instance"] for x in c["cases"]], ["AC-001", "AC-002"])
                if text.startswith("前置条件"):
                    self.assertEqual([x["environment"]["initial_title"] for x in c["cases"]], ["新对话"] * 2)

    @unittest.skipUnless(os.environ.get("NASUS_PERSONAL_CHROMIUM"), "Requires local Chromium.")
    def test_missing_agent_evidence_keeps_the_normal_result_and_reports_the_gap(self):
        with site() as (url, chats):
            f = self.start(BRIEF, url.removesuffix("/chat") + "/refused")
            detail = f.run_once("blocked")
            report = detail["runs"][0]["report"]
            self.assertEqual(f.calls, ["review"])
            self.assertEqual(len(chats), 2)
            self.assertEqual(sorted(chats.values()), [[], [('false', '法国的首都是哪座城市？请只回答中文城市名')]])
            self.assertEqual([r["status"] for r in report["coverage"]], ["passed", "unverified"])
            self.assertFalse(report["eligible"])
            self.assertFalse(detail["signature"])
            self.assertNotIn("preparation_report", detail)

    @unittest.skipUnless(os.environ.get("NASUS_PERSONAL_CHROMIUM"), "Requires local Chromium.")
    def test_complete_browser_flow(self):
        with site() as (url, chats):
            f = test_delegate_flow.DelegationTests()
            self.addCleanup(f.doCleanups)
            f.setUp()
            agent = agent_service.AgentService(f.ws)
            start = agent_store.Start(project="配送", message="请帮我全程测试以下需求。\n" + BRIEF)
            chat = agent.dispatch(new_id(), start, project=f.pid)
            with f.ws.transaction() as db:
                proposal = agent_store.detail(db, chat["id"])["messages"][1]["test_proposal"]
            self.assertEqual(f.ws.detail(proposal["design_id"])["requirement"], BRIEF)
            self.assertFalse(f.service.run_next())
            link = dict(task_id=chat["id"], turn_id=chat["turn_id"])
            command = cycle_store.Delegate(**proposal, chat=link, url=url, authorized=True,
                                           browser_authorized=True, allow_writes=True, prepare_sessions=True)
            f.id = f.service.dispatch(f.pid, command, new_id())["id"]
            detail = f.run_once("awaiting_signoff")
            self.assertEqual(f.calls, ["review"])
            self.assertEqual(len(chats), 2)
            self.assertEqual(sorted(chats.values()), [
                [('false', '法国的首都是哪座城市？请只回答中文城市名')],
                [('true', '太阳系中最大的行星是哪一颗？请只回答中文名称')]])
            report = detail["runs"][0]["report"]
            self.assertTrue(report["eligible"])
            self.assertEqual([c["status"] for c in report["coverage"]], ["passed", "passed"])
            self.assertFalse(detail["signature"])
            self.assertTrue(all(k not in report["markdown"] for k in chats))
            with f.ws.transaction() as db:
                self.assertTrue(cycle_store.get(db, f.pid, f.id)["delegation"]["dialogue_contract"])
                message = agent_store.detail(db, chat["id"])["messages"][1]
                self.assertEqual(message["test_proposal"]["cycle_id"], f.id)
                self.assertIn("通过 2/2", message["content"])
