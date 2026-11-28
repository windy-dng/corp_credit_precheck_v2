"""SQLite 持久化：申请单 / 材料 / 分页文本 / 预审批次 / 规则命中 / 审计日志。"""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from src import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS applications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    app_no TEXT UNIQUE NOT NULL,
    company_name TEXT NOT NULL,
    credit_code TEXT NOT NULL,
    product_type TEXT NOT NULL,
    amount_wan TEXT NOT NULL,          -- Decimal 以字符串存储，避免浮点误差
    term_months INTEGER NOT NULL,
    guarantee_type TEXT NOT NULL,
    apply_date TEXT NOT NULL,
    status TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1, -- 乐观锁：每次状态迁移 / 要素修改 / 材料增删 +1
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS materials (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    app_id INTEGER NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
    filename TEXT NOT NULL,
    stored_path TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    doc_type TEXT NOT NULL,
    doc_type_source TEXT NOT NULL,     -- auto | manual
    year INTEGER,
    n_pages INTEGER NOT NULL,
    source_note TEXT,
    uploaded_by TEXT NOT NULL,
    uploaded_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS material_pages (
    material_id INTEGER NOT NULL REFERENCES materials(id) ON DELETE CASCADE,
    page INTEGER NOT NULL,
    text TEXT NOT NULL,
    layout TEXT,                       -- 版面保持文本（真实年报按列取数用），可为空
    PRIMARY KEY (material_id, page)
);
CREATE TABLE IF NOT EXISTS precheck_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    app_id INTEGER NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
    run_at TEXT NOT NULL,
    actor TEXT NOT NULL,
    outcome TEXT NOT NULL,             -- need_supplement | pending_review
    checklist_json TEXT NOT NULL,
    summary_json TEXT NOT NULL,
    rules_version TEXT NOT NULL,
    checklist_version TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS rule_results (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER NOT NULL REFERENCES precheck_runs(id) ON DELETE CASCADE,
    app_id INTEGER NOT NULL,
    rule_id TEXT NOT NULL,
    name TEXT NOT NULL,
    category TEXT NOT NULL,
    severity TEXT NOT NULL,
    status TEXT NOT NULL,
    scope TEXT NOT NULL,
    message TEXT NOT NULL,
    evidence_json TEXT NOT NULL,
    calc_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    actor TEXT NOT NULL,
    app_id INTEGER,
    action TEXT NOT NULL,
    detail_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS users (
    username TEXT PRIMARY KEY,          -- user:officer_li
    display_name TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('客户经理', '审批岗')),
    password_hash TEXT                  -- pbkdf2_sha256$迭代$盐$摘要；NULL = 不能经 API 登录
);
CREATE INDEX IF NOT EXISTS idx_audit_app ON audit_log(app_id, id);
CREATE INDEX IF NOT EXISTS idx_rr_run ON rule_results(run_id);
"""

_lock = threading.RLock()


def now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


class Database:
    def __init__(self, path: Path | str | None = None):
        self.path = Path(path or config.DB_PATH)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA busy_timeout = 5000")
        self.conn.execute("PRAGMA journal_mode = WAL")
        self.conn.executescript(SCHEMA)
        cols = {r[1] for r in self.conn.execute("PRAGMA table_info(material_pages)")}
        if "layout" not in cols:  # 旧库幂等迁移
            self.conn.execute("ALTER TABLE material_pages ADD COLUMN layout TEXT")
        if "actor_role" not in {r[1] for r in self.conn.execute("PRAGMA table_info(audit_log)")}:
            self.conn.execute("ALTER TABLE audit_log ADD COLUMN actor_role TEXT")
        if "version" not in {r[1] for r in self.conn.execute("PRAGMA table_info(applications)")}:
            self.conn.execute("ALTER TABLE applications ADD COLUMN version INTEGER NOT NULL DEFAULT 1")
        if "password_hash" not in {r[1] for r in self.conn.execute("PRAGMA table_info(users)")}:
            self.conn.execute("ALTER TABLE users ADD COLUMN password_hash TEXT")
        from src.security.auth import demo_users
        for u, d, r, ph in demo_users():
            self.conn.execute("INSERT OR IGNORE INTO users(username, display_name, role, password_hash) VALUES (?,?,?,?)",
                              (u, d, r, ph))
            if ph:   # 旧库里已有但没有口令哈希的演示账号补齐
                self.conn.execute("UPDATE users SET password_hash=? WHERE username=? AND password_hash IS NULL", (ph, u))
        self.conn.commit()

    @contextmanager
    def tx(self):
        with _lock:
            try:
                yield self.conn
                self.conn.commit()
            except Exception:
                self.conn.rollback()
                raise

    def query(self, sql: str, args=()) -> list[dict]:
        with _lock:
            return [dict(r) for r in self.conn.execute(sql, args).fetchall()]

    def one(self, sql: str, args=()) -> dict | None:
        rows = self.query(sql, args)
        return rows[0] if rows else None

    # ---- 审计：写入与业务操作同事务，保证「做了就有记录」
    @staticmethod
    def audit(conn, actor: str, app_id: int | None, action: str, detail: dict | None = None):
        """操作人 + 角色一起落库；detail 落库前脱敏（信用代码/证件号/手机号/客户名）。"""
        from src.security.masking import mask_obj
        if actor == "system":
            role = "系统"
        else:
            r = conn.execute("SELECT role FROM users WHERE username=?", (actor,)).fetchone()
            role = r[0] if r else "未登记"
        names = []
        if app_id is not None:
            r = conn.execute("SELECT company_name FROM applications WHERE id=?", (app_id,)).fetchone()
            names = [r[0]] if r else []
        conn.execute("INSERT INTO audit_log(ts, actor, actor_role, app_id, action, detail_json) VALUES (?,?,?,?,?,?)",
                     (now(), actor, role, app_id, action,
                      json.dumps(mask_obj(detail or {}, names), ensure_ascii=False, default=str)))

    def role_of(self, actor: str) -> str | None:
        r = self.one("SELECT role FROM users WHERE username=?", (actor,))
        return r["role"] if r else None

    def user_by_username(self, username: str) -> dict | None:
        return self.one("SELECT username, display_name, role, password_hash FROM users WHERE username=?", (username,)) if username else None
