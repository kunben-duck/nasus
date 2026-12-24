"""P16 runs against a disposable local page, with no real user files or external services."""
import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import os
from threading import Thread
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from apps.api.app.personal import cycle_files, cycle_intent, cycle_login_ui, cycle_ui_runner as runner


class SyntheticFiles(unittest.TestCase):
    def test_memory_fixtures(self):
        for name in ("预算.v2.xlsx", "样本.docx", "说明.txt", "导入.csv", "图像.PNG"):
            payload = cycle_files.generate(name)
            self.assertEqual(payload["name"], name)
            self.assertTrue(payload["buffer"])
            if name.endswith(("xlsx", "docx")):
                with ZipFile(BytesIO(payload["buffer"])) as archive:
                    self.assertIn("[Content_Types].xml", archive.namelist())
            if name.endswith("PNG"):
                self.assertTrue(payload["buffer"].startswith(b"\x89PNG"))

    def test_no_paths_or_device_names_even_on_non_windows(self):
        for name in ("/tmp/x.txt", "C:\\tmp\\x.txt", "../x.txt", "..／x.txt", "LPT1.txt", "NUL.txt",
                     "COM².txt", "con .txt", "x.js", "x.xlsm", "a.txt:stream.txt", "x\0.txt", ".txt"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                cycle_files.generate(name)


_APP = """<!doctype html><meta charset=utf-8><link rel=icon href="data:,">
<h1 aria-label="会话标题" id=heading>private-heading</h1>
<input type=file aria-label="附件" id=upload accept=".xlsx">
<textarea aria-label="问题" id=question></textarea><button id=send>发送</button>
<div data-role=assistant>private-old-result</div>
<a href="/export" download="result.csv">直链</a><a href="/export">附件下载</a>
<button id=exporter>导出</button><button id=empty>空白</button>
<input aria-label="搜索" id=search>
<div draggable=true>任务</div><div id=finish>完成</div><output id=out></output>
<script>
if(location.pathname==='/new') heading.innerText='';
if(location.pathname==='/wrong') heading.removeAttribute('aria-label');
if(location.pathname==='/stale') out.textContent='上传完成';
if(location.pathname==='/delayed') upload.removeAttribute('aria-label');
if(location.pathname==='/hidden') {
 upload.hidden=true; upload.removeAttribute('aria-label');
 const opener=document.createElement('button');opener.textContent='上传文件';
 opener.onclick=()=>upload.click();document.body.append(opener);
 send.hidden=true;question.enterKeyHint='send';
 question.onkeydown=e=>{if(e.key==='Enter'){e.preventDefault();send.onclick();}};
}
upload.onchange=async () => {
 if(['/selected','/stale'].includes(location.pathname)) return;
 const file=upload.files[0], data=new FormData(); data.append('budget',file);
 await fetch(location.pathname==='/rejected'?'/reject':'/upload',{method:'POST',body:data});
 if(!heading.innerText) heading.innerText=file.name.replace(/\\.xlsx$/,'');
 out.innerText='上传完成';
};
send.onclick=async () => {
 const input=question.value;
 await fetch('/send',{method:'POST',body:input});
 if(location.pathname==='/silent'){
   document.body.insertAdjacentHTML('beforeend','<div role="log"><p>用户消息</p></div>' +
    '<div data-role="assistant">正在生成…</div>');
   return;
 }
 const reply=document.createElement('div');
 reply.dataset.role='assistant'; reply.ariaBusy='true'; reply.innerText='生成中';
 document.body.append(reply);
 setTimeout(()=>{
   reply.innerText='private-result-'+input; reply.ariaBusy='false';
   heading.innerText='private-changed';
   question.replaceWith(question.cloneNode());
 },160);
};
function save(body){
 const a=document.createElement('a');
 a.href=URL.createObjectURL(new Blob([body])); a.download="result.csv";
 a.click(); URL.revokeObjectURL(a.href);
}
exporter.onclick=()=>save('private-export');
empty.onclick=()=>save('');
search.onkeydown=e=>{if(e.key==='Enter')out.textContent='按键完成'};
finish.ondragover=e=>e.preventDefault();
finish.ondrop=e=>{e.preventDefault();out.textContent='拖动完成'};
</script>"""


class Site(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def respond(self, body, download=False, status=200):
        self.send_response(status)
        self.send_header("Content-Type", "text/csv" if download else "text/html")
        if download:
            self.send_header("Content-Disposition", "attachment;filename=result.csv")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.server.calls.append(self.path)
        if self.path == "/export":
            self.respond(b"private-export", True)
        else:
            self.respond(_APP.encode())

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.writes.append((self.path, body))
        self.respond(b"ok", status=422 if self.path == "/reject" else 200)


@unittest.skipUnless(os.environ.get("NASUS_PERSONAL_CHROMIUM"), "Requires local Chromium.")
class Browser(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qa = ThreadingHTTPServer(("127.0.0.1", 0), Site)
        cls.addClassCleanup(cls.qa.server_close)
        Thread(target=cls.qa.serve_forever, args=(0.03,), daemon=True).start()
        cls.addClassCleanup(cls.qa.shutdown)

    def execute(self, *rows, path="/", writes=False):
        content = dict(title="test", precondition="", steps=[dict(action=x, expected=y) for x, y in rows])
        case = dict(case_id="test", entry_path=path, auto_ui=True, content=content, steps=cycle_intent.plan(content, path))
        self.qa.calls, self.qa.writes, self.frames = [], [], []
        events = []
        with patch.object(runner, "ASSERT_SECONDS", 1.5):
            result = runner.execute(f"http://127.0.0.1:{self.qa.server_port}", case, events.append,
                                    allow_writes=writes, stopping=lambda: False,
                                    frame=lambda meta, image: self.frames.append(meta))
        self.assertEqual(events, result["steps"])
        self.assertNotIn("private-", str((result, self.frames)))
        return result

    def test_upload_over_multipart_and_baseline(self):
        result = self.execute(("已有会话，在“附件”上传文件“预算.v2.xlsx”", "会话标题保持不变"), writes=True)
        self.assertEqual(result["status"], "passed", result)
        self.assertEqual(len(self.qa.writes), 1)
        self.assertIn(b"[Content_Types].xml", self.qa.writes[0][1])

    def test_weak_assertion_needs_upload_receipt(self):
        row = ("已有会话，仅上传“预算.v2.xlsx”", "会话标题保持不变")
        for path, expected in (("/selected", 0), ("/rejected", 1)):
            with self.subTest(path=path):
                result = self.execute(row, path=path, writes=True)
                self.assertEqual(result["status"], "unverified", result)
                self.assertIn("上传", result["summary"])
                self.assertEqual(len(self.qa.writes), expected)

    def test_stale_success_or_generic_heading_is_not_evidence(self):
        for path, row in (("/stale", ("仅上传“预算.v2.xlsx”", "页面显示“上传完成”")),
                          ("/wrong", ("已有会话，仅上传“预算.v2.xlsx”", "会话标题保持不变"))):
            with self.subTest(path=path):
                result = self.execute(row, path=path, writes=True)
                self.assertEqual(result["status"], "unverified", result)
                self.assertFalse(self.qa.writes)

    def test_hidden_chooser_and_explicit_enter_hint_each_execute_once(self):
        result = self.execute(("仅上传“预算.v2.xlsx”", "页面显示“上传完成”"),
                              ("在“问题”输入框发送“甲”", "回复包含“甲”"), path="/hidden", writes=True)
        self.assertEqual(result["status"], "passed", result)
        self.assertEqual([url for url, _ in self.qa.writes], ["/upload", "/send"])

    def test_new_title_and_wrong_precondition(self):
        row = ("会话不存在，仅上传“预算.v2.xlsx”", "会话标题显示“预算.v2”")
        result = self.execute(row, writes=True)
        self.assertEqual(result["status"], "unverified", result)
        self.assertFalse(self.qa.writes)
        result = self.execute(row, path="/new", writes=True)
        self.assertEqual(result["status"], "passed", result)

    def test_download_sources(self):
        result = self.execute(*[(f"点击“{label}”", "下载文件“result.csv”") for label in ("直链", "附件下载", "导出")])
        self.assertEqual(result["status"], "passed", result)
        self.assertEqual(self.qa.calls.count("/export"), 2)
        result = self.execute(("点击“空白”", "下载文件“result.csv”"))
        self.assertEqual(result["status"], "failed", result)
        self.assertIn("为空", result["summary"])
        result = self.execute(("点击“直链”", "下载文件“other.csv”"))
        self.assertEqual(result["status"], "failed", result)
        self.assertIn("文件名", result["summary"])
        self.assertEqual(self.qa.calls.count("/export"), 1)

    def test_new_reply_per_turn_and_dynamic_title_after_rerender(self):
        result = self.execute(("在“问题”输入框依次发送“甲”、“乙”", "回复包含“乙”，会话标题发生变化，会话标题长度不超过50个字符"), writes=True)
        self.assertEqual(result["status"], "passed", result)
        self.assertEqual(self.qa.writes, [("/send", s.encode()) for s in ("甲", "乙")])
        self.assertTrue(any(f["phase"] == "live" and "第 2 轮" in f["assertion"] for f in self.frames))

    def test_generated_message_preserves_linebreak_and_spaces(self):
        result = self.execute(("在“问题”输入框发送包含换行和多余空格的51个字符", "收到回复"), writes=True)
        self.assertEqual(result["status"], "passed", result)
        message = self.qa.writes[0][1].decode()
        self.assertEqual(len(message), 51)
        self.assertIn("\n  ", message)

    def test_no_retry_or_reuse_of_old_reply(self):
        result = self.execute(("在“问题”输入框依次发送“甲”、“乙”", "回复包含“result”"), path="/silent", writes=True)
        self.assertEqual(result["status"], "unverified", result)
        self.assertIn("未重复发送", result["summary"])
        self.assertEqual(len(self.qa.writes), 1)

    def test_approved_tab_discovers_delayed_label_and_parks_after_export(self):
        async def approved():
            from playwright.async_api import async_playwright
            async with async_playwright() as pw:
                browser = await runner._launch(pw)
                try:
                    page = await browser.new_page(service_workers="block", accept_downloads=False)
                    await page.context.route("**/*", lambda route: route.abort())
                    rows = [dict(action="在“附件”上传文件“预算.v2.xlsx”", expected="页面显示“上传完成”"),
                            dict(action="点击“导出”", expected="下载文件“result.csv”")]
                    content = dict(title="test", precondition="", steps=rows)
                    case = dict(case_id="test", entry_path="/delayed", auto_ui=True, content=content,
                                steps=cycle_intent.plan(content, "/delayed"))
                    def on_frame(meta, image):
                        frames.append(meta)
                        if meta["step"] == 2 and meta["phase"] == "live" and "重新识别" in meta["assertion"]:
                            asyncio.create_task(page.evaluate("upload.setAttribute('aria-label','附件')"))

                    result = await cycle_login_ui.execute(page, f"http://127.0.0.1:{self.qa.server_port}",
                                                         case, events.append, allow_writes=True,
                                                         frame=on_frame,
                                                         stopping=lambda: False)
                    self.assertEqual(page.url, "about:blank")
                    self.assertEqual(result["status"], "passed", result)
                    self.assertEqual(events, result["steps"])
                finally:
                    await browser.close()

        self.qa.calls, self.qa.writes, events, frames = [], [], [], []
        asyncio.run(approved())
        self.assertEqual(len(self.qa.writes), 1)
        self.assertIn(b"[Content_Types].xml", self.qa.writes[0][1])
        self.assertNotIn("private-", str((events, frames)))
        self.assertTrue(any("重新识别" in f["assertion"] for f in frames))

    def test_keyboard_and_drag(self):
        result = self.execute(("在“搜索”输入框按下 Enter", "页面显示“按键完成”"),
                              ("将“任务”拖动到“完成”", "页面显示“拖动完成”"), writes=True)
        self.assertEqual(result["status"], "passed", result)

    def test_writes_require_approval(self):
        for action, expected in (("上传文件“预算.v2.xlsx”", "页面显示“上传完成”"), ("在“问题”输入框发送“甲”", "收到回复"),
                                 ("将“任务”拖动到“完成”", "页面显示“拖动完成”"), ("在“搜索”输入框按下 Enter", "页面显示“按键完成”")):
            result = self.execute((action, expected))
            self.assertEqual(result["status"], "unverified", result)
            self.assertIn("写入授权", result["summary"])
            self.assertFalse(self.qa.writes)
