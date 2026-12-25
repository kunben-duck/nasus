"""Process-owned index workers; report creation is local, AI is opt-in only."""
from __future__ import annotations

import json
import logging
import re
import threading
import time

from watchfiles import watch

from . import code_index as idx, code_tree, impact, model_logs, provider
from .storage import Conflict, encode, new_id, one, project_id


def message(exc):
    if isinstance(exc, (Conflict, provider.ModelError)):
        return str(exc)
    if isinstance(exc, PermissionError):
        return "无法读取目录或文件，请检查本机权限。上一次完整画像已保留。"
    if isinstance(exc, OSError):
        return "目录或文件暂不可读，未覆盖上一次完整画像。"
    return "本次处理失败，请核对文件、目录权限及本地仓库。"


def command(db, key, args, create):
    fingerprint = code_tree.sha(encode(args).encode())
    row = db.execute("SELECT * FROM commands WHERE id=?", (key,)).fetchone()
    if row:
        if row["fingerprint"] != fingerprint:
            raise Conflict("操作编号对应其他输入。")
        return json.loads(row["result"])
    result = create()
    db.execute("INSERT INTO commands VALUES(?,?,?)", (key, fingerprint, encode(result)))
    return result


class CodeService:
    def __init__(self, ws):
        self.ws = ws
        self.lock = threading.RLock()
        self.stop = threading.Event()
        self.watchers = {}
        self.scanning = set()
        self.previews = {}
        self.wake = threading.Event()
        self.ai_wake = threading.Event()
        self.worker = threading.Thread(target=self.run, args=(False, self.wake), daemon=True)
        self.ai_worker = threading.Thread(target=self.run, args=(True, self.ai_wake), daemon=True)

    def start(self):
        with self.ws.transaction(write=True) as db:
            db.execute("""UPDATE code_advice SET state='unknown',error='调用中断，结果未知。没有自动重发。'
                          WHERE state='sending'""")
            db.execute("UPDATE code_advice SET state='queued' WHERE state='unlocking'")
            db.execute("""UPDATE code_reports SET state='failed',error='上次分析中断，请重新核对比较端点。'
                          WHERE state='running'""")
        self.worker.start()
        self.ai_worker.start()
        self.sync()

    def close(self):
        self.stop.set()
        self.wake.set()
        self.ai_wake.set()
        with self.lock:
            threads = list(self.watchers.values())
            for event, _, _ in threads:
                event.set()
        for _, _, thread in threads:
            thread.join(timeout=1)
        self.worker.join(timeout=5)
        self.ai_worker.join(timeout=5)

    def sync(self):
        with self.lock, self.ws.transaction() as db:
            active = {r[0] for r in db.execute("SELECT id FROM code_roots WHERE active=1")}
            for rid in self.watchers.keys() - active:
                self.watchers.pop(rid)[0].set()
            for rid in active - self.watchers.keys():
                end, trigger = threading.Event(), threading.Event()
                thread = threading.Thread(target=self.listen, args=(rid, end, trigger), daemon=True)
                self.watchers[rid] = end, trigger, thread
                thread.start()

    def update(self, rid, end):
        with self.lock:
            self.scanning.add(rid)
        try:
            with self.ws.transaction() as db:
                binding = idx.active(db, rid)
            if not end.is_set():
                idx.refresh(self.ws, binding)
        except Exception as error:
            with self.ws.transaction(write=True) as db:
                db.execute("UPDATE code_roots SET error=? WHERE id=? AND active=1", (message(error), rid))
        finally:
            with self.lock:
                self.scanning.discard(rid)

    def listen(self, rid, end, trigger):
        while not end.is_set():
            self.update(rid, end)
            try:
                with self.ws.transaction() as db:
                    path = idx.check(idx.active(db, rid))
                last = time.monotonic()
                for changes in watch(path, stop_event=end, debounce=650, step=200,
                                     rust_timeout=800, yield_on_timeout=True, raise_interrupt=False):
                    if end.is_set():
                        break
                    if changes or trigger.is_set() or time.monotonic() - last > 45:
                        trigger.clear()
                        self.update(rid, end)
                        last = time.monotonic()
            except Exception:
                # Some network / virtual filesystems cannot provide native events.
                for _ in range(20):
                    if end.wait(.5) or trigger.is_set():
                        trigger.clear()
                        break

    def preview(self, path, exclusions):
        try:
            proposal = idx.directory_preview(path, exclusions)
        except Exception as exc:
            raise Conflict(message(exc)) from None
        key = new_id()
        with self.lock:
            self.previews = {k: v for k, v in self.previews.items() if v[0] > time.monotonic()}
            self.previews[key] = time.monotonic() + 600, proposal
        return {"token": key, **{k: v for k, v in proposal.items() if k != "identity"}}

    def bind(self, key, project, token):
        with self.lock:
            expiry, preview = self.previews.get(token, (0, None))
        if preview and time.monotonic() < expiry:
            try:
                if preview != idx.directory_preview(preview["path"], preview["exclude"]):
                    raise Conflict("目录内容已变化，请重新预览。")
            except Exception as exc:
                raise Conflict(message(exc)) from None

        def save():
            if not preview or time.monotonic() >= expiry:
                raise Conflict("目录预览已过期，请重新预览。")
            pid = project_id(db, project)
            if db.execute("SELECT 1 FROM code_roots WHERE active=1 AND path=? AND project_id=?",
                          (preview["path"], pid)).fetchone():
                raise Conflict("当前项目已接入此目录。")
            rid = new_id()
            db.execute("INSERT INTO code_roots(id,project_id,path,identity,exclusions) VALUES(?,?,?,?,?)",
                       (rid, pid, preview["path"], preview["identity"], preview["exclude"]))
            return {"id": rid, "project_id": pid}

        with self.ws.transaction(write=True) as db:
            result = command(db, key, ["bind", project, token], save)
        with self.lock:
            self.previews.pop(token, None)
        self.sync()
        return result

    def list_roots(self, project):
        with self.lock, self.ws.transaction() as db:
            roots = []
            for row in db.execute("""SELECT c.id,c.active,c.path,c.error,c.current_id,c.exclusions
                                     FROM code_roots c JOIN projects p ON p.id=c.project_id
                                     WHERE p.name=? ORDER BY c.rowid DESC""", (project,)):
                reports = [dict(r) for r in db.execute("""SELECT id,state,error,created,args FROM code_reports
                                                         WHERE root_id=? ORDER BY rowid DESC""", (row["id"],))]
                roots.append({**row, "busy": row["id"] in self.scanning, "reports": [
                    {**r, "args": json.loads(r["args"])} for r in reports]})
            return roots

    def submit(self, key, options):
        def save():
            row = idx.active(db, options.root_id)
            if not row["current_id"] or row["error"]:
                raise Conflict("请先完成有效的结构画像。")
            rid = new_id()
            db.execute("""INSERT INTO code_reports(id,root_id,args,fingerprint,state)
                          VALUES(?,?,?,?,'queued')""",
                       (rid, row["id"], options.model_dump_json(), row["current_id"]))
            return {"id": rid, "job_id": rid}
        with self.ws.transaction(write=True) as db:
            result = command(db, key, ["compare", options.model_dump()], save)
        self.wake.set()
        return result

    def report(self, rid):
        with self.ws.transaction() as db:
            row = one(db, "SELECT * FROM code_reports WHERE id=?", rid)
            root = one(db, "SELECT * FROM code_roots WHERE id=?", row["root_id"])
            data = json.loads(row["body"] or "{}")
            current = {c["id"]: c["revision"] for c in idx.case_list(db, root["project_id"])}
            for c in data.get("recommendations", []):
                c["outdated"] = current.get(c["id"]) != c["revision"]
            if "changes" in data:
                # Old snapshots remain immutable. Never credit obsolete or draft evidence.
                accepted = {path for c in data["recommendations"] if c["confirmed"] and not c["outdated"]
                            for path in c.get("evidence_paths", [c["path"]] if c["level"] == "direct" else [])}
                data["gaps"] = sorted({c["path"] for c in data["changes"]} - accepted)
            jobs = [dict(r) for r in db.execute("""SELECT * FROM code_advice
                        WHERE report_id=? ORDER BY rowid DESC""", (rid,))]
            for job in jobs:
                job["reply"] = json.loads(job["reply"] or "null")
                job["usage"] = json.loads(job["usage"] or "{}")
            return {**data, "id": rid, "state": row["state"], "error": row["error"], "root_id": root["id"],
                    "snapshot": row["fingerprint"], "args": json.loads(row["args"]),
                    "chosen": json.loads(row["chosen"]), "advice": jobs, "active": bool(root["active"])}

    def explain(self, rid, key, model):
        def create():
            row = one(db, "SELECT * FROM code_reports WHERE id=? AND state='done'", rid)
            root = idx.active(db, row["root_id"])
            one(db, "SELECT id FROM models WHERE active=1 AND id=?", model)
            body = json.loads(row["body"])
            signature = code_tree.sha(encode([root["id"], root["exclusions"], model, impact.VERSION,
                                              body["meta"]["start"], body["meta"]["end"], body["changes"]]).encode())
            previous = db.execute("""SELECT * FROM code_advice WHERE signature=? AND
                                  state IN ('queued','unlocking','sending','done') ORDER BY rowid DESC LIMIT 1""",
                                  (signature,)).fetchone()
            if previous and previous["report_id"] == rid:
                return {"job_id": previous["id"]}
            identifier = new_id()
            if previous and previous["state"] == "done":
                db.execute("""INSERT INTO code_advice(id,report_id,model_id,signature,state,reply,served,elapsed)
                              VALUES(?,?,?,?,'cached',?,?,0)""",
                           (identifier, rid, model, signature, previous["reply"], previous["served"]))
            elif previous:
                raise Conflict("相同证据的解读仍在进行。")
            else:
                db.execute("""INSERT INTO code_advice(id,report_id,model_id,signature,state)
                              VALUES(?,?,?,?,'queued')""", (identifier, rid, model, signature))
            return {"job_id": identifier}

        with self.ws.transaction(write=True) as db:
            result = command(db, key, ["explain", rid, model], create)
        self.ai_wake.set()
        return result

    def run(self, ai, wake):
        table, state = ("code_advice", "unlocking") if ai else ("code_reports", "running")
        while not self.stop.is_set():
            wake.clear()
            try:
                with self.ws.transaction(write=True) as db:
                    job = db.execute(f"SELECT * FROM {table} WHERE state='queued' ORDER BY rowid LIMIT 1").fetchone()
                    if job:
                        db.execute(f"UPDATE {table} SET state=? WHERE id=?", (state, job["id"]))
                if job:
                    self.process(dict(job))
                    continue
            except Exception:
                # Leave uncertain sends untouched until restart; no payload logging.
                logging.error("代码分析队列暂不可用，请检查目录和数据库。")
            wake.wait(10)

    def process(self, job):
        started = time.monotonic()
        is_ai = "report_id" in job
        try:
            with self.ws.transaction() as db:
                report = one(db, "SELECT * FROM code_reports WHERE id=?", job["report_id"]) if is_ai else job
                binding = idx.active(db, report["root_id"])
            if not is_ai:
                body = impact.build(self.ws, binding, impact.Comparison.model_validate_json(job["args"]))
                with self.ws.transaction(write=True) as db:
                    idx.active(db, binding["id"])
                    db.execute("UPDATE code_reports SET body=?,state='done' WHERE id=?", (encode(body), job["id"]))
                return
            with self.ws.transaction() as db:
                one(db, "SELECT id FROM models WHERE id=? AND active=1", job["model_id"])
            key = self.ws.model_keys.get(job["model_id"])
            if self.stop.is_set():
                return
            payload = impact.context(binding, json.loads(report["body"]))
            with self.ws.transaction(write=True) as db:
                idx.active(db, binding["id"])
                model = one(db, "SELECT name,url,model FROM models WHERE id=? AND active=1", job["model_id"])
                if self.stop.is_set():
                    return
                db.execute("UPDATE code_advice SET state='sending' WHERE id=?", (job["id"],))
            with model_logs.bind(self.ws, source="code", model_id=job["model_id"], project_id=binding["project_id"],
                                 task_id=job["report_id"], activity_id=job["id"], role="analyst", label="代码变更解读"):
                reply = provider.request(provider.ModelConfig(**dict(model)), key, impact.PROMPT, payload, 1400)
                try:
                    advice = impact.Advice.model_validate_json(reply.content)
                    if re.search(r"(?i)\bTC[-_]\w+", reply.content):
                        raise ValueError()
                except ValueError:
                    model_logs.failure("advice", "模型未按要求返回解读。")
                    raise Conflict("模型未按要求返回解读，请检查后重试。") from None
            with self.ws.transaction(write=True) as db:
                db.execute("""UPDATE code_advice SET state='done',reply=?,usage=?,served=?,elapsed=? WHERE id=?""",
                           (advice.model_dump_json(), encode(reply.usage), reply.model,
                            round((time.monotonic() - started) * 1000), job["id"]))
        except Exception as exc:
            state = "unknown" if isinstance(exc, provider.ModelError) and exc.unknown else "failed"
            table = "code_advice" if is_ai else "code_reports"
            with self.ws.transaction(write=True) as db:
                db.execute(f"UPDATE {table} SET state=?,error=? WHERE id=?", (state, message(exc), job["id"]))
