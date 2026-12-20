"""Personal code projects: native local repositories, SQLite and read-only endpoints."""
import json
import tempfile
import threading
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from dulwich import porcelain
from fastapi.testclient import TestClient

from apps.api.app.personal import code_index as idx, code_tree, impact, provider
from apps.api.app.personal.api import create_app
from apps.api.app.personal.code_service import CodeService
from apps.api.app.personal.storage import Conflict, Workspace

ACTOR = b"Nasus Tests <test@example.invalid>"


class CodeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.root = self.home / "sample"
        self.root.mkdir()
        self.ws = Workspace(self.home / "workspace")
        self.model = self.enterContext(patch.object(provider, "request",
                                                   side_effect=AssertionError("offline only")))
        self.key = self.enterContext(patch.object(provider, "read_key", return_value="offline"))
        self.path = self.root / "app.py"
        self.path.write_text("def title():\n    return 1\n", encoding="utf-8")

    def init_git(self):
        self.repo = self.enterContext(closing(porcelain.init(self.root)))
        return self.commit()

    def commit(self):
        porcelain.add(self.repo, paths=[self.path])
        return porcelain.commit(self.repo, message=b"sample", author=ACTOR, committer=ACTOR,
                                sign=False, no_verify=True).decode()

    def bind(self):
        self.service = CodeService(self.ws)
        preview = self.service.preview(str(self.root), "")
        self.rid = self.service.bind("initial-bind", "sample", preview["token"])["id"]
        self.addCleanup(self.stop_watch)
        self.wait(lambda: self.binding()["current_id"])
        self.base = self.binding()["current_id"]

    def stop_watch(self):
        for end, _, thread in self.service.watchers.values():
            end.set()
            thread.join(2)

    def binding(self):
        with self.ws.transaction() as db:
            return idx.active(db, self.rid)

    def compare(self, mode="workspace", base="", target="", strategy="merge-base"):
        return impact.build(self.ws, self.binding(), impact.Comparison(
            root_id=self.rid, mode=mode, base=base, target=target, strategy=strategy))

    def wait(self, function):
        deadline = time.monotonic() + 7
        while time.monotonic() < deadline:
            if value := function():
                return value
            time.sleep(.05)
        self.fail("timed out waiting for a local task")

    def test_ignore_links_and_language_boundaries(self):
        for name in ("private.py", "ignored.py", "out.cpp", "config.py", ".env"):
            (self.root / name).write_text("not for indexing")
        (self.root / ".gitignore").write_text("ignored.py\n")
        (self.root / "leak.py").write_text('password = "not-a-real-key"')
        (self.root / "unknown.java").write_text("class A {}")
        try:
            (self.root / "alias.py").symlink_to(self.path)
        except OSError:
            pass  # Windows without Developer Mode may prohibit creating links.
        selected = code_tree.scan(self.root, "private.py\n*.cpp")[0]
        self.assertEqual(set(selected), {"app.py", "unknown.java"})
        self.assertEqual(code_tree.parse("x.java", "")["status"], "仅文本")
        self.assertIn("未解析", code_tree.parse("x.py", "def :")["status"])
        static = code_tree.parse("src/X.vue", '<script>import thing from "@/a.js";</script>')
        edges, _ = code_tree.graph({"src/X.vue": static, "src/a.js": code_tree.parse("a.js", "")})
        self.assertEqual(edges[0]["to"], "src/a.js")

    def test_incremental_snapshots_delete_rename_recovery_and_revocation(self):
        (self.root / "caller.py").write_text("from app import title\ntitle()\n")
        self.bind()
        self.assertEqual(idx.details(self.ws, self.rid, "")["edges"][0]["call"], 2)
        for n in range(20):
            self.path.write_text(f"def title():\n    return {n+2}\n")
        self.service.watchers[self.rid][1].set()
        self.wait(lambda: self.binding()["current_id"] != self.base)
        self.assertEqual(idx.details(self.ws, self.rid, "")["snapshots"][0]["parsed"], 1)
        self.stop_watch()
        row = self.binding()
        self.path.rename(self.root / "new.py")
        idx.refresh(self.ws, row)
        details = idx.details(self.ws, self.rid, "")
        self.assertEqual(details["edges"], [])
        self.assertEqual(details["snapshots"][0]["parsed"], 0)
        self.assertEqual([c["kind"] for c in self.compare("snapshot", self.base,
                         self.binding()["current_id"])["changes"]], ["deleted", "added"])
        previous = self.binding()
        with patch.object(code_tree, "scan", side_effect=PermissionError):
            self.service.update(self.rid, threading.Event())
        self.assertEqual(self.binding()["current_id"], previous["current_id"])
        self.assertIn("权限", self.binding()["error"])
        (self.root / "new.py").unlink()
        idx.refresh(self.ws, self.binding())
        self.assertEqual(idx.details(self.ws, self.rid, "")["snapshots"][0]["files"], 1)
        with self.assertRaises(Conflict):
            idx.load_snapshot(self.ws, "different-root", self.base)
        self.model.assert_not_called()

    def test_branch_modes_and_direction_do_not_change_index(self):
        base = self.init_git()
        self.path.write_text("def title():\n    return 2\n")
        feature = self.commit()
        self.repo.refs[b"refs/heads/feature"] = feature.encode()
        self.repo.refs[b"HEAD"] = base.encode()
        self.path.write_text("def title():\n    return 3\n")
        main = self.commit()
        self.bind()
        result = self.compare("branch", main, "refs/heads/feature")
        self.assertEqual(result["meta"]["start"], base)
        self.assertIn("return 1", result["changes"][0]["hunks"][0]["minus"])
        direct = self.compare("branch", main, feature, "direct")
        self.assertIn("return 3", direct["changes"][0]["hunks"][0]["minus"])
        reverse = self.compare("commit", feature, main)
        self.assertIn("return 3", reverse["changes"][0]["hunks"][0]["plus"])
        self.assertEqual(self.compare()["changes"], [])
        self.assertEqual(self.repo.head().decode(), main)
        for roots in ([], [base.encode(), feature.encode()]):
            with patch("apps.api.app.personal.code_git.find_merge_base", return_value=roots):
                with self.assertRaisesRegex(Conflict, "共同祖先"):
                    self.compare("branch", main, feature)
        with self.assertRaises(Conflict):
            self.compare("commit", "0" * 40, main)

    def test_staged_unstaged_untracked_and_reverted(self):
        self.init_git()
        self.bind()
        self.path.write_text("staged = 1")
        porcelain.add(self.repo, paths=[self.path])
        self.path.write_text("def title():\n    return 1\n")
        (self.root / "new.py").write_text("v=1")
        result = self.compare()
        self.assertEqual(result["meta"]["layers"],
                         {"staged": ["app.py"], "unstaged": ["app.py"], "untracked": ["new.py"]})
        self.assertEqual([c["path"] for c in result["changes"]], ["new.py"])
        self.assertEqual(result["recommendations"], [])
        self.assertEqual(result["gaps"], ["new.py"])

    def test_evidence_and_recommendations(self):
        metadata = {p: code_tree.parse(p, body) for p, body in {
            "apps/articles/models.py": "class Article: pass",
            "apps/articles/api.py": "from articles.models import Article\n@router.put('/article')\ndef update(): pass",
            "root.py": "from articles.api import update",
        }.items()}
        changes = [{"path": "apps/articles/models.py", "hunks": [{"plus": "newslug", "minus": "slug"}]}]
        reached, _ = impact.reach([changes[0]["path"]], metadata, "after")
        self.assertEqual([p["depth"] for p in reached], [1, 2])
        self.assertEqual(reached[0]["routes"], [["PUT /article", 2]])
        cases = [dict(id=str(i), revision=1, confirmed=True, point="", title=t, number=str(i))
                 for i,t in enumerate(["文章标题", "阅读文章", "登录", "slug 字段"])]
        links = [dict(case_id="0", path=changes[0]["path"], revision=1),
                 dict(case_id="1", path="root.py", revision=1)]
        ranked, gaps = impact.rank(changes, reached, cases, links)
        self.assertEqual([(r["id"], r["level"]) for r in ranked],
                         [("0", "direct"), ("1", "dependency"), ("3", "review")])
        self.assertEqual(gaps, [])
        cases[0]["confirmed"] = False
        self.assertEqual(impact.rank(changes, reached, cases, links)[1], [changes[0]["path"]])
        cases[0]["confirmed"] = True
        links[0]["revision"] = 2
        self.assertEqual(impact.rank(changes, reached, cases, links)[1], [changes[0]["path"]])

    def test_api_explicit_ai_only_and_local_queue_independence(self):
        self.init_git()
        self.path.write_text("def title():\n    return 42\n")
        url = "http://127.0.0.1:17658"
        with self.ws.transaction(write=True) as db:
            db.execute("INSERT INTO models VALUES('active','test','https://example.org','test',1,'now')")
        with TestClient(create_app(self.ws, Path("output/personal/portal"), url), base_url=url) as client:
            client.headers.update({"X-Personal-Session": client.get("/").text.split(
                'name="personal-session" content="')[1].split('"')[0]})
            def post(route, data, key="test-code"):
                res = client.post("/local/v1/" + route, json=data, headers={"Idempotency-Key": key})
                res.raise_for_status()
                return res.json()

            proposal = post("code/preview", {"path": str(self.root)})
            args = {"project": "p", "token": proposal["token"]}
            bound = post("code/bind", args)
            self.assertEqual(post("code/bind", args), bound)
            rid = bound["id"]
            self.wait(lambda: client.get("/local/v1/code?project=p").json()[0]["current_id"])
            def report(pid):
                return client.get("/local/v1/comparisons/" + pid).json()
            options = {"mode": "workspace", "root_id": rid}
            pid = post("comparisons", options, "first-report")["id"]
            self.wait(lambda: report(pid)["state"] == "done")
            self.model.assert_not_called()
            gated = threading.Event()
            self.key.side_effect = lambda _: gated.wait(7)
            self.model.side_effect = [provider.Reply('{"summary":"说明","risks":[],"suggestions":[]}', {}, "test")]
            action = "comparisons/" + pid + "/explain"
            first = post(action, {"model_id":"active"}, "explain-first")
            try:
                self.wait(lambda: report(pid)["advice"][0]["state"] == "unlocking")
                second = post("comparisons", options, "second-report")["id"]
                self.wait(lambda: report(second)["state"] == "done")
                self.model.assert_not_called()
            finally:
                gated.set()
            self.wait(lambda: report(pid)["advice"][0]["state"] == "done")
            self.assertEqual(post(action, {"model_id":"active"}, "other-key"), first)
            self.assertEqual(self.model.call_count, 1)
            self.assertNotIn(str(self.root), json.dumps(self.model.call_args.args[3]))
            post("code/" + rid + "/revoke", {})
            self.assertFalse(report(pid)["active"])
            self.assertEqual(client.post("/local/v1/" + action, json={"model_id":"active"},
                             headers={"Idempotency-Key":"after-revoke"}).status_code, 409)
