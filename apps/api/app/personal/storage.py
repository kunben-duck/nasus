"""Private SQLite workspace, isolated from the team application and its migrations."""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from uuid import uuid4

from platformdirs import user_data_path

from . import case_search, provider
from .design import Case, PROMPT_VERSION


def default_home() -> Path:
    return user_data_path("Nasus Personal", appauthor=False)


def new_id() -> str:
    return uuid4().hex


def encode(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


class Conflict(Exception):
    pass


SCHEMA = """
BEGIN IMMEDIATE;
CREATE TABLE models (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, url TEXT NOT NULL, model TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 0, tested_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE UNIQUE INDEX one_active ON models(active) WHERE active=1;
CREATE TABLE projects (id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE);
CREATE TABLE designs (
    id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects,
    requirement TEXT NOT NULL, dialogue TEXT NOT NULL DEFAULT '[]',
    criteria TEXT NOT NULL DEFAULT '[]', status TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE jobs (
    id TEXT PRIMARY KEY, design_id TEXT NOT NULL REFERENCES designs, model_id TEXT NOT NULL REFERENCES models,
    phase TEXT NOT NULL, version TEXT NOT NULL, state TEXT NOT NULL, input TEXT NOT NULL,
    error TEXT, reply TEXT, usage TEXT, served_model TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
CREATE UNIQUE INDEX running ON jobs(design_id) WHERE state IN ('queued','sending','received');
CREATE TABLE points (
    id TEXT PRIMARY KEY, design_id TEXT NOT NULL REFERENCES designs, job_id TEXT NOT NULL REFERENCES jobs,
    title TEXT NOT NULL, criteria TEXT NOT NULL
);
CREATE TABLE cases (id TEXT PRIMARY KEY, point_id TEXT NOT NULL REFERENCES points);
CREATE TABLE revisions (
    case_id TEXT NOT NULL REFERENCES cases, revision INTEGER NOT NULL, content TEXT NOT NULL,
    confirmed INTEGER NOT NULL, saved_at TEXT DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY(case_id,revision)
);
CREATE TABLE commands (id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, result TEXT NOT NULL);
PRAGMA user_version=1;
COMMIT;
"""


def upgrade_v2(db):
    # Imported cases have no model invocation. Keep the original point ids
    # (and hence all existing case/revision references) when making job_id optional.
    db.execute("PRAGMA foreign_keys=OFF")
    try:
        db.executescript("""
            BEGIN IMMEDIATE;
            CREATE TABLE sources (
                id TEXT PRIMARY KEY, filename TEXT NOT NULL, digest TEXT NOT NULL,
                kind TEXT NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );
            ALTER TABLE designs ADD COLUMN source_id TEXT REFERENCES sources;
            ALTER TABLE designs ADD COLUMN mode TEXT NOT NULL DEFAULT 'auto';
            ALTER TABLE designs ADD COLUMN scope TEXT NOT NULL DEFAULT '[]';
            ALTER TABLE designs ADD COLUMN scope_confirmed INTEGER NOT NULL DEFAULT 0;
            ALTER TABLE cases ADD COLUMN number TEXT;
            ALTER TABLE cases ADD COLUMN requirement_ref TEXT;
            ALTER TABLE cases ADD COLUMN source_row INTEGER;
            ALTER TABLE jobs ADD COLUMN input_digest TEXT;
            CREATE TABLE points_v2 (
                id TEXT PRIMARY KEY, design_id TEXT NOT NULL REFERENCES designs, job_id TEXT REFERENCES jobs,
                title TEXT NOT NULL, criteria TEXT NOT NULL
            );
            INSERT INTO points_v2 SELECT * FROM points ORDER BY rowid;
            DROP TABLE points;
            ALTER TABLE points_v2 RENAME TO points;
            CREATE INDEX points_by_design ON points(design_id);
            CREATE INDEX cases_by_point ON cases(point_id);
            CREATE INDEX jobs_by_design ON jobs(design_id);
            PRAGMA user_version=2;
        """)
        if db.execute("PRAGMA foreign_key_check").fetchone():
            raise sqlite3.IntegrityError("升级前后关联检查失败，已撤销升级。")
        db.commit()
    finally:
        db.rollback()
        db.execute("PRAGMA foreign_keys=ON")


def project_id(db, name):
    name = name.strip()
    if not name:
        raise Conflict("请填写项目名称。")
    db.execute("INSERT INTO projects VALUES(?,?) ON CONFLICT(name) DO NOTHING", (new_id(), name))
    return one(db, "SELECT id FROM projects WHERE name=?", name)["id"]


def insert_case(db, point_id, content, *, number=None, reference=None, row=None):
    cid = new_id()
    db.execute("""INSERT INTO cases(id,point_id,number,requirement_ref,source_row)
                  VALUES(?,?,?,?,?)""", (cid, point_id, number, reference, row))
    db.execute("INSERT INTO revisions(case_id,revision,content,confirmed) VALUES(?,1,?,0)",
               (cid, content.model_dump_json()))
    case_search.index(db, cid, 1, content.model_dump(), number)
    return cid


def one(db, statement, *params):
    row = db.execute(statement, params).fetchone()
    if not row:
        raise Conflict("记录不存在或已变更，请刷新后重试。")
    return row


def transition(db, design_id, status):
    db.execute("""UPDATE designs SET status=?, revision=revision+1,
                  updated_at=CURRENT_TIMESTAMP WHERE id=?""", (status, design_id))


def input_digest(db, design_id, model_id, phase, payload):
    import hashlib
    context = one(db, """SELECT requirement,dialogue,criteria,scope,mode,scope_confirmed,source_id
                         FROM designs WHERE id=?""", design_id)
    model = one(db, "SELECT id,url,model,tested_at FROM models WHERE id=?", model_id)
    return hashlib.sha256(encode([list(context), list(model), phase, payload]).encode()).hexdigest()


def enqueue(db, design_id: str, phase: str, model_id: str, inputs: dict) -> str:
    job_id = new_id()
    payload = encode(inputs)
    db.execute("""INSERT INTO jobs(id,design_id,phase,version,model_id,state,input,input_digest)
                  VALUES(?,?,?,?,?,'queued',?,?)""",
               (job_id, design_id, phase, PROMPT_VERSION, model_id, payload,
                input_digest(db, design_id, model_id, phase, payload)))
    transition(db, design_id, "queued")
    return job_id


class Workspace:
    def __init__(self, home: Path):
        self.model_keys = provider.ModelKeys()
        home.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.attachments = home / "attachments"
        self.attachments.mkdir(exist_ok=True, mode=0o700)
        self.path = home / "personal.sqlite3"
        db = self.connect()
        try:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version not in range(12):
                raise RuntimeError("数据版本较新，请使用匹配的个人版打开。")
            db.execute("PRAGMA journal_mode=WAL")
            if version == 0:
                db.executescript(SCHEMA)
            if 0 < version < 11:
                backup = home / f"before-v{version + 1}-{new_id()}.sqlite3"
                with closing(sqlite3.connect(backup)) as copy:
                    db.backup(copy)
                    if copy.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                        raise RuntimeError("备份校验失败，未升级数据库。")
            if version < 2:
                upgrade_v2(db)
            if version < 3:
                from .code_index import SCHEMA as code_schema
                db.executescript(code_schema)
            if version < 4:
                from .agent_store import SCHEMA as task_schema
                db.executescript(task_schema)
            if version < 5:
                from .agent_artifacts import SCHEMA as artifact_schema
                db.executescript(artifact_schema)
            if version < 6:
                case_search.upgrade(db)
            if version < 7:
                from .node_store import SCHEMA as output_schema
                db.executescript(output_schema)
            if version < 8:
                from .browser_preview import SCHEMA as browser_schema
                db.executescript(browser_schema)
            if version < 9:
                from .cycle_store import SCHEMA as cycle_schema
                db.executescript(cycle_schema)
            if version < 10:
                from .cycle_frames import SCHEMA as frames_schema
                db.executescript("BEGIN IMMEDIATE;" + frames_schema + "PRAGMA user_version=10; COMMIT;")
            if version < 11:
                # A v10 worker would start queued children without checking dependencies.
                from .cycle_batches import SCHEMA as batch_schema
                db.executescript("BEGIN IMMEDIATE;" + batch_schema + "PRAGMA user_version=11; COMMIT;")
            db.execute("""CREATE INDEX IF NOT EXISTS cases_by_number ON cases(
                       lower(coalesce(nullif(number,''),'TC-'||substr(id,1,12))))""")
            # Additive preferences preserve existing projects and their frozen cycles.
            db.execute("""CREATE TABLE IF NOT EXISTS browser_preference (
                id INTEGER PRIMARY KEY CHECK(id=1), path TEXT NOT NULL, revision INTEGER NOT NULL)""")
            # Existing models, including keyed local models, must still unlock
            # their OS credential. Only a successful keyless setup adds a row.
            db.execute("""CREATE TABLE IF NOT EXISTS keyless_local_models (
                model_id TEXT PRIMARY KEY REFERENCES models(id) ON DELETE CASCADE)""")
            for row in db.execute("SELECT model_id FROM keyless_local_models"):
                self.model_keys.register_keyless(row["model_id"])
            db.execute("""CREATE TABLE IF NOT EXISTS disabled_skills (
                project_id TEXT NOT NULL REFERENCES projects, skill_id TEXT NOT NULL,
                PRIMARY KEY(project_id,skill_id))""")
            db.execute("""CREATE TABLE IF NOT EXISTS ui_experience (
                project_id TEXT NOT NULL REFERENCES projects ON DELETE CASCADE,
                target TEXT NOT NULL, kind TEXT NOT NULL, strategy TEXT NOT NULL,
                PRIMARY KEY(project_id,target,kind))""")
        finally:
            db.close()

        from .model_log_store import Store
        self.model_logs = Store(home)

    def connect(self):
        db = sqlite3.connect(self.path, timeout=8, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        return db

    @contextmanager
    def transaction(self, *, write=False):
        db = self.connect()
        try:
            with db:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield db
        finally:
            db.close()

    def add_model(self, config: provider.Connection) -> str:
        from . import model_logs
        key = config.api_key.get_secret_value().strip()
        if not key and not config.is_local:
            raise Conflict("请输入 API Key。")
        identifier = new_id()
        with model_logs.bind(self, source="connect", model_id=identifier, role="tester", label="测试模型连接"):
            provider.test_connection(config, key)
        if key:
            provider.save_key(identifier, key)
        with self.transaction(write=True) as db:
            db.execute("""INSERT INTO models(id,name,model,url,active)
                          VALUES(?,?,?,?,NOT EXISTS(SELECT 1 FROM models))""",
                       (identifier, config.name, config.model, config.url))
            if not key:
                db.execute("INSERT INTO keyless_local_models(model_id) VALUES(?)", (identifier,))
        if key:
            self.model_keys.remember(identifier, key)
        else:
            self.model_keys.register_keyless(identifier)
        return identifier

    def activate(self, identifier):
        with self.transaction(write=True) as db:
            one(db, "SELECT id FROM models WHERE id=?", identifier)
            db.execute("UPDATE models SET active=0 WHERE active=1")
            db.execute("UPDATE models SET active=1 WHERE id=?", (identifier,))

    def overview(self):
        from .agent_store import model_map, settings, summaries
        with self.transaction() as db:
            try:
                model_map(db, settings(db))
                ready = True
            except Conflict:
                ready = False
            return {
                "agent_ready": ready,
                "tasks": summaries(db),
                "generator_id": one(db, "SELECT generator FROM agent_settings")[0],
                "models": [dict(r) for r in db.execute("SELECT * FROM models ORDER BY rowid")],
                "projects": [dict(r) for r in db.execute("SELECT * FROM projects ORDER BY rowid")],
                "designs": [dict(r) for r in db.execute("""
                    SELECT id, project_id, substr(requirement,1,80) AS title, status, mode, revision, updated_at
                    FROM designs ORDER BY updated_at DESC,rowid DESC""")],
            }

    def detail(self, identifier):
        with self.transaction() as db:
            item = dict(one(db, "SELECT * FROM designs WHERE id=?", identifier))
            for name in ("dialogue", "criteria", "scope"):
                item[name] = json.loads(item[name])
            if item["source_id"]:
                item["source"] = dict(one(db, "SELECT filename,digest FROM sources WHERE id=?", item["source_id"]))
            item["jobs"] = [
                {**r, "usage": json.loads(r["usage"] or "{}"),
                 "point_numbers": json.loads(r["point_numbers"] or "[]")} for r in db.execute("""
                    SELECT jobs.id,phase,version,state,error,usage,model_id,models.model,served_model,created_at,
                      CASE WHEN phase='batch' THEN (
                        SELECT json_group_array(json_extract(value, '$.number'))
                        FROM json_each(jobs.input,'$.points')
                      ) END AS point_numbers
                    FROM jobs JOIN models ON model_id=models.id WHERE design_id=? ORDER BY jobs.rowid""",
                    (identifier,))]
            points = {}
            for r in db.execute("SELECT * FROM points WHERE design_id=? ORDER BY rowid", (identifier,)):
                points[r["id"]] = {**r, "criteria": json.loads(r["criteria"]), "cases": []}
            cases = {}
            for r in db.execute("""
                SELECT c.point_id,c.number,c.requirement_ref,c.source_row,r.* FROM revisions r JOIN cases c ON r.case_id=c.id
                JOIN points p ON p.id=c.point_id WHERE p.design_id=? ORDER BY c.rowid, r.revision""",
                (identifier,)):
                cid = r["case_id"]
                if cid not in cases:
                    cases[cid] = {"id": cid, "versions": [], "number": r["number"] or "TC-" + cid[:12],
                                  "requirement_ref": r["requirement_ref"], "source_row": r["source_row"]}
                    points[r["point_id"]]["cases"].append(cases[cid])
                cases[cid]["versions"].append({
                    "revision": r["revision"], "confirmed": bool(r["confirmed"]),
                    "saved_at": r["saved_at"], **json.loads(r["content"]),
                })
            item["points"] = list(points.values())
            from .requirement_coverage import design_trace
            item["coverage"] = design_trace(item)
            return item

    def edit_case(self, design_id: str, case_id: str, expected: int, content: Case, confirm: bool):
        with self.transaction(write=True) as db:
            if one(db, "SELECT status FROM designs WHERE id=?", design_id)["status"] not in ("ready", "confirmed"):
                raise Conflict("请等所有批次完成后再编辑或确认。")
            row = one(db, """SELECT r.* FROM revisions r JOIN cases c ON c.id=r.case_id
                            JOIN points p ON p.id=c.point_id WHERE p.design_id=? AND c.id=?
                            ORDER BY revision DESC LIMIT 1""", design_id, case_id)
            if row["revision"] != expected:
                raise Conflict("该用例已在其他页面更新，请刷新后比较。")
            db.execute("INSERT INTO revisions(case_id,revision,content,confirmed) VALUES(?,?,?,?)",
                       (case_id, expected + 1, content.model_dump_json(), confirm))
            number = one(db, "SELECT number FROM cases WHERE id=?", case_id)[0]
            case_search.index(db, case_id, expected + 1, content.model_dump(), number)
            remaining = db.execute("""
                SELECT 1 FROM cases c JOIN points p ON p.id=c.point_id WHERE p.design_id=? AND
                (SELECT confirmed FROM revisions WHERE case_id=c.id ORDER BY revision DESC LIMIT 1)=0 LIMIT 1
            """, (design_id,)).fetchone()
            transition(db, design_id, "ready" if remaining else "confirmed")
