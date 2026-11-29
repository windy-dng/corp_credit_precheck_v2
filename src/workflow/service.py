"""业务编排：申请单 CRUD、材料登记、自动预审、状态迁移、材料问答。每个动作同事务写审计日志。"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
from datetime import date
from decimal import Decimal
from pathlib import Path

from src import config
from src.db.database import Database, now
from src.llm.client import OpenAICompatClient, get_llm_client
from src.materials.checklist import load_checklist, run_checklist
from src.materials.parser import ParsedDoc, Page, extract, read_pages
from src.rag.qa import answer as rag_answer, answer_controlled, extract_self_aliases
from src.rag.review_brief import generate_review_brief
from src.rag.retriever import HybridIndex, chunk_pages
from src.rules.engine import load_rules_config, run_rules
from src.security.auth import APPROVER, DECISION_TRANSITIONS, OFFICER, Forbidden
from src.workflow.state_machine import EDITABLE, TERMINAL, IllegalTransition, Status, check_transition, allowed_next


class NotFound(Exception):
    pass


class Conflict(Exception):
    pass


class VersionConflict(Conflict):
    """乐观锁冲突：调用方持有的 applications.version 已被别人更新。API 返回 409 version_conflict。"""

    def __init__(self, expected: int, current: int):
        self.expected_version, self.current_version = expected, current
        super().__init__(f"版本冲突：期望 v{expected}，当前 v{current}，申请单已被他人更新，请刷新后重试")


def _fresh(c, app_id: int, expected_version: int | None = None) -> dict:
    """在事务内重读申请单（持有 Database 全局锁），并校验调用方期望的版本。"""
    r = c.execute("SELECT * FROM applications WHERE id=?", (app_id,)).fetchone()
    if r is None:
        raise NotFound(f"申请单 {app_id} 不存在")
    row = dict(r)
    if expected_version is not None and row["version"] != expected_version:
        raise VersionConflict(expected_version, row["version"])
    return row


def _bump(c, row: dict) -> None:
    """CAS 递增版本：只有版本未变才能成功，否则抛 VersionConflict。"""
    cur = c.execute("UPDATE applications SET version=version+1, updated_at=? WHERE id=? AND version=?",
                    (now(), row["id"], row["version"]))
    if cur.rowcount == 0:
        r = c.execute("SELECT version FROM applications WHERE id=?", (row["id"],)).fetchone()
        raise VersionConflict(row["version"], r[0] if r else -1)
    row["version"] += 1


APP_FIELDS = ["company_name", "credit_code", "product_type", "amount_wan", "term_months", "guarantee_type", "apply_date"]


class PrecheckService:
    def __init__(self, db: Database | None = None, upload_dir: Path | None = None, as_of: date | None = None,
                 llm_client: OpenAICompatClient | None = None):
        self.as_of = as_of  # 预审基准日；None=今天。评测/测试固定日期以保证可复现
        self.db = db or Database()
        self.upload_dir = Path(upload_dir or config.UPLOAD_DIR)
        self.upload_dir.mkdir(parents=True, exist_ok=True)
        self._index_cache: dict[int, tuple[tuple, HybridIndex]] = {}
        self._llm_client = llm_client

    def _effective_llm_client(self) -> OpenAICompatClient | None:
        return self._llm_client if self._llm_client is not None else get_llm_client()

    # ------------------------------------------------------------ 申请单
    def create_application(self, data: dict, actor: str) -> dict:
        data = self._normalize(data)
        ts = now()
        with self.db.tx() as c:
            seq = c.execute("SELECT COUNT(*) FROM applications").fetchone()[0] + 1
            app_no = f"CP{ts[:10].replace('-', '')}{seq:04d}"
            while c.execute("SELECT 1 FROM applications WHERE app_no=?", (app_no,)).fetchone():
                seq += 1
                app_no = f"CP{ts[:10].replace('-', '')}{seq:04d}"
            cur = c.execute(
                "INSERT INTO applications(app_no, company_name, credit_code, product_type, amount_wan, term_months,"
                " guarantee_type, apply_date, status, created_by, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (app_no, data["company_name"], data["credit_code"], data["product_type"], data["amount_wan"],
                 data["term_months"], data["guarantee_type"], data["apply_date"], Status.RECEIVED.value, actor, ts, ts))
            app_id = cur.lastrowid
            Database.audit(c, actor, app_id, "create_application", {"app_no": app_no, **data})
        return self.get_application(app_id)

    @staticmethod
    def _normalize(data: dict) -> dict:
        d = dict(data)
        d["amount_wan"] = str(Decimal(str(d["amount_wan"]).replace(",", "")).quantize(Decimal("0.01")))
        d["term_months"] = int(d["term_months"])
        date.fromisoformat(d["apply_date"])
        return d

    def get_application(self, app_id: int) -> dict:
        a = self.db.one("SELECT * FROM applications WHERE id=?", (app_id,))
        if not a:
            raise NotFound(f"申请单 {app_id} 不存在")
        a["allowed_next"] = allowed_next(a["status"])
        return a

    def list_applications(self, actor: str | None = None) -> list[dict]:
        """客户经理只能看到自己名下的申请单；审批岗（或不传 actor）看全部。"""
        if actor and self.db.role_of(actor) == OFFICER:
            return self.db.query("SELECT * FROM applications WHERE created_by=? ORDER BY id DESC", (actor,))
        return self.db.query("SELECT * FROM applications ORDER BY id DESC")

    def check_access(self, app_id: int, actor: str, action: str) -> dict:
        """行级归属校验（防水平越权 / IDOR）：客户经理只能操作自己创建的申请单；审批岗可见全部（纵向权限另该。
        越权 → Forbidden(reason_code=owner_mismatch) + permission_denied 审计。system 直接放行。"""
        app = self.get_application(app_id)
        if actor == "system":
            return app
        role = self.db.role_of(actor)
        if role == APPROVER:
            return app
        if app["created_by"] == actor and role in (OFFICER, None):
            return app
        if role == OFFICER:
            err = Forbidden(actor, role, action, f"水平越权拦截：{actor} 无权操作他人创建的申请单 {app_id}", reason_code="owner_mismatch")
            self.audit_denied(app_id, actor, action, err, extra={"owner": app["created_by"]})
        else:
            err = Forbidden(actor, role, action)
            self.audit_denied(app_id, actor, action, err)
        raise err

    def update_application(self, app_id: int, patch: dict, actor: str, expected_version: int | None = None) -> dict:
        a = self.check_access(app_id, actor, "application.update")
        try:
            self._check_expected(a, expected_version)
            if Status(a["status"]) not in EDITABLE:
                raise Conflict(f"状态 {a['status']} 下不允许修改申请要素")
            with self.db.tx() as c:
                a = _fresh(c, app_id, expected_version)
                if Status(a["status"]) not in EDITABLE:
                    raise Conflict(f"状态 {a['status']} 下不允许修改申请要素")
                merged = self._normalize({**{k: a[k] for k in APP_FIELDS}, **{k: v for k, v in patch.items() if v is not None}})
                changes = {k: {"from": a[k], "to": merged[k]} for k in APP_FIELDS if str(a[k]) != str(merged[k])}
                c.execute("UPDATE applications SET " + ", ".join(f"{k}=?" for k in APP_FIELDS) + ", version=version+1, updated_at=? WHERE id=? AND version=?",
                          [merged[k] for k in APP_FIELDS] + [now(), app_id, a["version"]])
                Database.audit(c, actor, app_id, "update_application", {"changes": changes, "version": a["version"] + 1})
        except VersionConflict as e:
            self._audit_version_conflict(app_id, actor, "update_application", e)
            raise
        return self.get_application(app_id)

    def _check_expected(self, app: dict, expected_version: int | None) -> None:
        if expected_version is not None and app["version"] != expected_version:
            raise VersionConflict(expected_version, app["version"])

    def _audit_version_conflict(self, app_id: int, actor: str, action: str, e: VersionConflict) -> None:
        with self.db.tx() as c:
            Database.audit(c, actor, app_id, "version_conflict",
                           {"attempted": action, "expected_version": e.expected_version, "current_version": e.current_version})

    def delete_application(self, app_id: int, actor: str, expected_version: int | None = None) -> None:
        a = self.check_access(app_id, actor, "application.delete")
        try:
            self._check_expected(a, expected_version)
        except VersionConflict as e:
            self._audit_version_conflict(app_id, actor, "delete_application", e)
            raise
        if a["status"] != Status.RECEIVED.value:
            raise Conflict("仅「已收单」且未预审的申请可删除；进入流程后只能退回，以保留审计链")
        with self.db.tx() as c:
            c.execute("DELETE FROM applications WHERE id=?", (app_id,))
            Database.audit(c, actor, app_id, "delete_application", {"app_no": a["app_no"]})

    # ------------------------------------------------------------ 材料
    def add_material(self, app_id: int, src_path: Path, filename: str, actor: str,
                     doc_type: str | None = None, source_note: str = "", replace: bool = False,
                     expected_version: int | None = None) -> dict:
        a = self.check_access(app_id, actor, "material.upload")
        try:
            self._check_expected(a, expected_version)
        except VersionConflict as e:
            self._audit_version_conflict(app_id, actor, "upload_material", e)
            raise
        if Status(a["status"]) not in EDITABLE:
            raise Conflict(f"状态 {a['status']} 下不允许增补材料")
        raw = Path(src_path).read_bytes()
        sha = hashlib.sha256(raw).hexdigest()
        if self.db.one("SELECT id FROM materials WHERE app_id=? AND sha256=?", (app_id, sha)):
            raise Conflict(f"材料 {filename} 已登记（内容哈希重复）")
        dest_dir = self.upload_dir / str(app_id)
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / f"{sha[:12]}_{Path(filename).name}"
        dest.write_bytes(raw)
        pages = read_pages(dest)
        parsed = extract(filename, pages, doc_type)
        # 同类要件（财报按年度）只保留一份：replace=True 时替换旧件并留痕，否则拒绝，避免规则取数歧义
        same = [m for m in self.db.query("SELECT * FROM materials WHERE app_id=? AND doc_type=?", (app_id, parsed.doc_type))
                if parsed.doc_type != "unknown" and (parsed.doc_type != "financial_statement" or m["year"] == parsed.year)]
        if same and not replace:
            dest.unlink(missing_ok=True)
            raise Conflict(f"已存在同类材料「{same[0]['filename']}」，如需更正请勾选替换（replace）")
        try:
            with self.db.tx() as c:
                fresh = _fresh(c, app_id, expected_version)
                if Status(fresh["status"]) not in EDITABLE:
                    raise Conflict(f"状态 {fresh['status']} 下不允许增补材料")
                _bump(c, fresh)
                for m in same:
                    c.execute("DELETE FROM materials WHERE id=?", (m["id"],))
                    Database.audit(c, actor, app_id, "replace_material",
                                   {"old_material_id": m["id"], "old_filename": m["filename"], "new_filename": filename})
                cur = c.execute(
                    "INSERT INTO materials(app_id, filename, stored_path, sha256, doc_type, doc_type_source, year, n_pages,"
                    " source_note, uploaded_by, uploaded_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (app_id, filename, str(dest), sha, parsed.doc_type, "manual" if doc_type else "auto", parsed.year,
                     len(pages), source_note, actor, now()))
                mid = cur.lastrowid
                c.executemany("INSERT INTO material_pages(material_id, page, text, layout) VALUES (?,?,?,?)",
                              [(mid, p.page, p.text, p.layout if p.layout != p.text else None) for p in pages])
                Database.audit(c, actor, app_id, "upload_material",
                               {"material_id": mid, "filename": filename, "doc_type": parsed.doc_type,
                                "year": parsed.year, "pages": len(pages), "sha256": sha[:16]})
        except VersionConflict as e:
            dest.unlink(missing_ok=True)
            self._audit_version_conflict(app_id, actor, "upload_material", e)
            raise
        self._index_cache.pop(app_id, None)
        return self.db.one("SELECT * FROM materials WHERE id=?", (mid,))

    def delete_material(self, app_id: int, material_id: int, actor: str, expected_version: int | None = None) -> None:
        a = self.check_access(app_id, actor, "material.delete")
        try:
            self._check_expected(a, expected_version)
        except VersionConflict as e:
            self._audit_version_conflict(app_id, actor, "delete_material", e)
            raise
        if Status(a["status"]) not in EDITABLE:
            raise Conflict(f"状态 {a['status']} 下不允许删除材料")
        m = self.db.one("SELECT * FROM materials WHERE id=? AND app_id=?", (material_id, app_id))
        if not m:
            raise NotFound("材料不存在")
        try:
            with self.db.tx() as c:
                fresh = _fresh(c, app_id, expected_version)
                _bump(c, fresh)
                c.execute("DELETE FROM materials WHERE id=?", (material_id,))
                Database.audit(c, actor, app_id, "delete_material", {"material_id": material_id, "filename": m["filename"]})
        except VersionConflict as e:
            self._audit_version_conflict(app_id, actor, "delete_material", e)
            raise
        self._index_cache.pop(app_id, None)

    def list_materials(self, app_id: int) -> list[dict]:
        self.get_application(app_id)
        return self.db.query("SELECT id, filename, doc_type, doc_type_source, year, n_pages, source_note, uploaded_by,"
                             " uploaded_at FROM materials WHERE app_id=? ORDER BY id", (app_id,))

    def view_page(self, app_id: int, material_id: int, page: int, actor: str, purpose: str = "") -> dict:
        self.check_access(app_id, actor, "material.read")
        m = self.db.one("SELECT * FROM materials WHERE id=? AND app_id=?", (material_id, app_id))
        if not m:
            raise NotFound("材料不存在")
        p = self.db.one("SELECT * FROM material_pages WHERE material_id=? AND page=?", (material_id, page))
        if not p:
            raise NotFound(f"第 {page} 页不存在")
        with self.db.tx() as c:
            Database.audit(c, actor, app_id, "view_evidence",
                           {"material_id": material_id, "filename": m["filename"], "page": page, "purpose": purpose})
        return {"material_id": material_id, "filename": m["filename"], "page": page, "n_pages": m["n_pages"],
                "text": p["text"]}

    def _parsed_docs(self, app_id: int) -> list[tuple[int, ParsedDoc]]:
        out = []
        for m in self.db.query("SELECT * FROM materials WHERE app_id=? ORDER BY id", (app_id,)):
            pages = [Page(r["page"], r["text"], r["layout"] or r["text"]) for r in
                     self.db.query("SELECT page, text, layout FROM material_pages WHERE material_id=? ORDER BY page", (m["id"],))]
            forced = m["doc_type"] if m["doc_type_source"] == "manual" else None
            out.append((m["id"], extract(m["filename"], pages, forced)))
        return out

    # ------------------------------------------------------------ 预审
    def _transition(self, c, app: dict, to: str, actor: str, reason: str = ""):
        check_transition(app["status"], to, actor)
        cur = c.execute("UPDATE applications SET status=?, version=version+1, updated_at=? WHERE id=? AND version=?",
                        (to, now(), app["id"], app["version"]))
        if cur.rowcount == 0:      # CAS 失败：并发下有人先改了这张申请单
            r = c.execute("SELECT version FROM applications WHERE id=?", (app["id"],)).fetchone()
            raise VersionConflict(app["version"], r[0] if r else -1)
        Database.audit(c, actor, app["id"], "state_transition",
                       {"from": app["status"], "to": to, "reason": reason, "version": app["version"] + 1})
        app["status"] = to
        app["version"] += 1        # run_precheck 在同一事务里连续迁移两次，内存里的版本必须跟着增加

    def run_precheck(self, app_id: int, actor: str, expected_version: int | None = None) -> dict:
        app = self.check_access(app_id, actor, "precheck.run")
        self._check_expected(app, expected_version)
        docs = self._parsed_docs(app_id)
        if not docs:
            raise Conflict("尚未登记任何材料，无法预审")
        checklist_cfg, rules_cfg = load_checklist(), load_rules_config()
        with self.db.tx() as c:
            app.update(_fresh(c, app_id, expected_version))
            self._transition(c, app, Status.AUTO_PRECHECK.value, actor, "触发自动预审")
            chk = run_checklist(app, docs, checklist_cfg, as_of=self.as_of)
            results = run_rules(app, docs, rules_cfg)
            missing = [x for x in chk if x.status in ("missing", "invalid")]
            blocking = [r for r in results if r.status == "hit" and r.category in ("FIN", "CON") and r.severity == "high"]
            hits = [r for r in results if r.status == "hit"]
            outcome = Status.NEED_SUPPLEMENT.value if (missing or blocking) else Status.PENDING_REVIEW.value
            summary = {
                "materials": len(docs), "checklist_missing_or_invalid": [x.item_id for x in missing],
                "rules_evaluated": len(results), "rules_hit": [f"{r.rule_id}@{r.scope}" for r in hits],
                "blocking": [f"{r.rule_id}@{r.scope}" for r in blocking],
                "risk_flags": [f"{r.rule_id}@{r.scope}" for r in hits if r.category == "RISK"],
                "hit_by_severity": {s: sum(1 for r in hits if r.severity == s) for s in ("high", "medium", "low")},
            }
            cur = c.execute("INSERT INTO precheck_runs(app_id, run_at, actor, outcome, checklist_json, summary_json,"
                            " rules_version, checklist_version) VALUES (?,?,?,?,?,?,?,?)",
                            (app_id, now(), actor, outcome, json.dumps([x.to_dict() for x in chk], ensure_ascii=False),
                             json.dumps(summary, ensure_ascii=False), rules_cfg["version"], checklist_cfg["version"]))
            run_id = cur.lastrowid
            c.executemany(
                "INSERT INTO rule_results(run_id, app_id, rule_id, name, category, severity, status, scope, message,"
                " evidence_json, calc_json) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                [(run_id, app_id, r.rule_id, r.name, r.category, r.severity, r.status, r.scope, r.message,
                  json.dumps([e.__dict__ for e in r.evidence], ensure_ascii=False, default=str),
                  json.dumps(r.calc, ensure_ascii=False, default=str)) for r in results])
            for r in hits:
                Database.audit(c, "system", app_id, "rule_hit",
                               {"run_id": run_id, "rule_id": r.rule_id, "scope": r.scope, "severity": r.severity,
                                "message": r.message})
            for x in missing:
                Database.audit(c, "system", app_id, "checklist_issue",
                               {"run_id": run_id, "item_id": x.item_id, "status": x.status, "reason": x.reason})
            Database.audit(c, "system", app_id, "precheck_completed", {"run_id": run_id, "outcome": outcome, **summary})
            self._transition(c, app, outcome, "system",
                             "存在缺件/阻断项" if outcome == Status.NEED_SUPPLEMENT.value else "无阻断项，转人工确认")
        return self.get_precheck(app_id, run_id)

    def get_precheck(self, app_id: int, run_id: int | None = None, actor: str | None = None) -> dict:
        self.get_application(app_id)
        run = (self.db.one("SELECT * FROM precheck_runs WHERE id=? AND app_id=?", (run_id, app_id)) if run_id else
               self.db.one("SELECT * FROM precheck_runs WHERE app_id=? ORDER BY id DESC LIMIT 1", (app_id,)))
        if not run:
            raise NotFound("该申请尚未预审")
        rr = self.db.query("SELECT * FROM rule_results WHERE run_id=? ORDER BY id", (run["id"],))
        for r in rr:
            r["evidence"] = json.loads(r.pop("evidence_json"))
            r["calc"] = json.loads(r.pop("calc_json"))
        if actor:
            with self.db.tx() as c:
                Database.audit(c, actor, app_id, "view_precheck", {"run_id": run["id"]})
        return {"run_id": run["id"], "run_at": run["run_at"], "outcome": run["outcome"], "actor": run["actor"],
                "rules_version": run["rules_version"], "checklist_version": run["checklist_version"],
                "summary": json.loads(run["summary_json"]), "checklist": json.loads(run["checklist_json"]),
                "rules": rr}

    def _audit_rejected(self, app_id: int, actor: str, to: str, err: Exception):
        """被拒绝的迁移也要留痕（独立事务；原业务事务已回滚）。"""
        with self.db.tx() as c:
            Database.audit(c, actor, app_id, "transition_rejected",
                           {"from": self.get_application(app_id)["status"], "to": to, "error": str(err)})

    def audit_denied(self, app_id: int | None, actor: str, action: str, err: Exception, extra: dict | None = None):
        """越权尝试留痕（独立事务）。reason：role_forbidden（纵向）| owner_mismatch（横向 / IDOR）。"""
        with self.db.tx() as c:
            Database.audit(c, actor, app_id, "permission_denied",
                           {"attempted": action, "error": str(err), "reason": getattr(err, "reason_code", "role_forbidden"),
                            **(extra or {})})

    def transition(self, app_id: int, to: str, actor: str, reason: str = "", expected_version: int | None = None) -> dict:
        self.check_access(app_id, actor, f"transition→{to}")   # 归属校验在 try 之外，避免重复审计
        try:
            return self._transition_checked(app_id, to, actor, reason, expected_version)
        except IllegalTransition as e:
            self._audit_rejected(app_id, actor, to, e)
            raise
        except Forbidden as e:
            self.audit_denied(app_id, actor, f"transition→{to}", e)
            raise
        except VersionConflict as e:
            self._audit_version_conflict(app_id, actor, f"transition→{to}", e)
            raise

    def precheck(self, app_id: int, actor: str, expected_version: int | None = None) -> dict:
        """API 入口：发起预审；非法时同样记录 transition_rejected；版本冲突记录 version_conflict。"""
        self.check_access(app_id, actor, "precheck.run")
        try:
            return self.run_precheck(app_id, actor, expected_version)
        except IllegalTransition as e:
            self._audit_rejected(app_id, actor, Status.AUTO_PRECHECK.value, e)
            raise
        except VersionConflict as e:
            self._audit_version_conflict(app_id, actor, "precheck.run", e)
            raise

    def _transition_checked(self, app_id: int, to: str, actor: str, reason: str = "",
                            expected_version: int | None = None) -> dict:
        app = self.get_application(app_id)
        self._check_expected(app, expected_version)
        if to == Status.AUTO_PRECHECK.value:
            pc = self.run_precheck(app_id, actor, expected_version)
            return {"application": self.get_application(app_id), "precheck": pc}
        check_transition(app["status"], to, actor)          # 先判状态是否合法（409），再判角色（403）
        if (app["status"], to) in DECISION_TRANSITIONS and self.db.role_of(actor) != APPROVER:
            # 审批类迁移只能由审批岗做：在 service 层校验，绕过 API 直接调用也拦得住
            raise Forbidden(actor, self.db.role_of(actor), f"{app['status']}→{to}",
                            f"{app['status']} → {to} 只能由审批岗操作，当前操作人 {actor}（{self.db.role_of(actor) or '未登记角色'}）")
        if to in (Status.CONFIRMED.value, Status.REJECTED.value) and not reason.strip():
            raise IllegalTransition("人工确认/退回必须填写意见（reason）")
        with self.db.tx() as c:
            fresh = _fresh(c, app_id, expected_version)
            self._transition(c, fresh, to, actor, reason)
        return {"application": self.get_application(app_id)}

    # ------------------------------------------------------------ 材料问答
    def _index(self, app_id: int):
        mats = self.db.query("SELECT id, sha256 FROM materials WHERE app_id=? ORDER BY id", (app_id,))
        key = tuple((m["id"], m["sha256"]) for m in mats)
        cached = self._index_cache.get(app_id)
        docs = self._parsed_docs(app_id)
        if cached and cached[0] == key:
            idx = cached[1]
        else:
            chunks = []
            for mid, d in docs:
                chunks += chunk_pages(mid, d.filename, d.doc_type, [(p.page, p.text) for p in d.pages], year=d.year)
            idx = HybridIndex(chunks)
            self._index_cache[app_id] = (key, idx)
        st = {d.year: {"cur": d.statement.get("cur", {}), "prev": d.statement.get("prev", {}),
                       "material_id": mid, "filename": d.filename, "unit": getattr(d, "unit", "万元")}
              for mid, d in docs if d.doc_type == "financial_statement" and d.year}
        return idx, st

    def _app_identity(self, app: dict) -> tuple[str, str, str]:
        """只用本申请自己的身份：全称，以及（若来自真实年报）与该全称对应的那一份 meta 里的简称和证券代码。
        不把其他公司的名单拿来做主体识别。"""
        name = app.get("company_name") or ""
        short = ticker = ""
        for m in self.real_reports().values():
            if m.get("name") == name:
                short = (m.get("short") or "") or ""
                ticker = str(m.get("code") or "")
                break
        return name, short, ticker

    def _self_aliases(self, app_id: int, name: str) -> tuple[str, ...]:
        """从本申请自己上传的材料原文里自动抽本公司简称/曾用简称/证券代码（按材料指纹缓存）。"""
        mats = self.db.query("SELECT id, sha256 FROM materials WHERE app_id=? ORDER BY id", (app_id,))
        key = (name, tuple((m["id"], m["sha256"]) for m in mats))
        cache = self.__dict__.setdefault("_alias_cache", {})
        if cache.get(app_id, (None,))[0] != key:
            texts = [r["text"] for m in mats for r in
                     self.db.query("SELECT text FROM material_pages WHERE material_id=? ORDER BY page", (m["id"],))]
            names, tickers = extract_self_aliases(texts, name)
            cache[app_id] = (key, tuple(sorted(names | tickers)))
        return cache[app_id][1]

    def ask(self, app_id: int, question: str, actor: str, mode: str = "hybrid", strategy: str = "auto",
            *, enable_tools: bool = True, enable_verifier: bool = True) -> dict:
        app = self.check_access(app_id, actor, "qa.ask")
        idx, st = self._index(app_id)
        # 可回答年份 = 报表年度 + 其比较期（上年）+ 申请年度；其余年份一律拒答
        years = set(st) | {y - 1 for y in st} | {int(app["apply_date"][:4])}
        def rule_check():   # 勾稽类问题：复用规则引擎（只读，不改变申请状态）
            return run_rules(app, self._parsed_docs(app_id), load_rules_config())
        name, short, ticker = self._app_identity(app)
        self_aliases = self._self_aliases(app_id, name)

        client = self._effective_llm_client()
        use_llm = (strategy == "llm_controlled" and client is not None) or (strategy == "auto" and client is not None)
        llm_audit: dict = {}
        if use_llm:
            ans_obj, llm_audit = answer_controlled(
                question, idx, st, years, llm_client=client, mode=mode, company=name,
                rule_check=rule_check, company_short=short, company_ticker=ticker,
                company_aliases=self_aliases, enable_tools=enable_tools, enable_verifier=enable_verifier,
            )
            ans = ans_obj.to_dict()
        else:
            ans_obj = rag_answer(question, idx, st, years, mode=mode, company=name,
                                 rule_check=rule_check, company_short=short, company_ticker=ticker,
                                 company_aliases=self_aliases)
            if strategy == "llm_controlled" and client is None:
                ans_obj.diagnostics = {**ans_obj.diagnostics, "strategy": "deterministic_fallback",
                                       "llm_unavailable": "LLM_MODE=off 或未配置 LLM_API_KEY"}
            elif strategy == "deterministic":
                ans_obj.diagnostics = {**ans_obj.diagnostics, "strategy": "deterministic"}
            ans = ans_obj.to_dict()

        with self.db.tx() as c:
            if llm_audit:
                Database.audit(c, actor, app_id, "llm_call", llm_audit)
            Database.audit(c, actor, app_id, "ask_material",
                           {"question": question, "refused": ans["refused"], "route": ans["route"],
                            "strategy": strategy,
                            "citations": [f"{x['filename']}#p{x['page']}" for x in ans["citations"]]})
        return ans

    def review_brief(self, app_id: int, actor: str, strategy: str = "auto", run_id: int | None = None) -> dict:
        """基于预审结果生成可溯源人工复核简报草稿（带规则/页码锚点硬校验，绝不出具授信意见）。"""
        app = self.check_access(app_id, actor, "application.read")
        try:
            pc = self.get_precheck(app_id, run_id=run_id)
        except NotFound as e:
            raise Conflict("该申请尚未运行自动预审，请先运行预审后再生成复核简报") from e
        brief, llm_audit = generate_review_brief(
            app, pc, llm_client=self._effective_llm_client(), strategy=strategy,
        )
        with self.db.tx() as c:
            if llm_audit:
                Database.audit(c, actor, app_id, "llm_call", llm_audit)
            Database.audit(c, actor, app_id, "generate_review_brief", {
                "run_id": pc["run_id"],
                "strategy": brief.get("strategy"),
                "verified": bool((brief.get("verification") or {}).get("ok")),
                "blocking_count": len(brief.get("blocking_items") or []),
                "risk_count": len(brief.get("risk_points") or []),
                "question_count": len(brief.get("verification_questions") or []),
            })
        return brief

    def audit_log(self, app_id: int) -> list[dict]:
        rows = self.db.query("SELECT * FROM audit_log WHERE app_id=? ORDER BY id", (app_id,))
        for r in rows:
            r["detail"] = json.loads(r.pop("detail_json"))
        return rows

    # ------------------------------------------------------------ 样例
    def samples(self) -> dict:
        p = config.SAMPLES_DIR / "manifest.json"
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}

    def create_from_sample(self, key: str, actor: str, fmt: str = "pdf", skip: list[str] | None = None) -> dict:
        man = self.samples()
        if key not in man:
            raise NotFound(f"样例 {key} 不存在")
        s = man[key]
        app = self.create_application({k: s[k] for k in ["company_name", "credit_code", "product_type", "term_months",
                                                          "guarantee_type", "apply_date"]} | {"amount_wan": s["amount_wan"]}, actor)
        for f in s["files"]:
            if skip and f in skip:
                continue
            path = config.SAMPLES_DIR / key / fmt / f"{f}.{fmt}"
            self.add_material(app["id"], path, path.name, actor, source_note=s["source"])
        return self.get_application(app["id"])

    # ------------------------------------------------------------ 真实公开年报（演示/评测用）
    def real_reports(self) -> dict:
        out = {}
        if config.REAL_DIR.exists():
            for d in sorted(config.REAL_DIR.iterdir()):
                if (d / "meta.json").exists():
                    out[d.name] = json.loads((d / "meta.json").read_text(encoding="utf-8"))
        return out

    def create_from_real(self, slug: str, actor: str, fmt: str = "pdf") -> dict:
        """以公开年报节选作为「报表材料」建一笔演示申请。注意：公开年报不是贷款申请材料，
        申请要素（金额/期限/担保方式）为演示占位值，要件清单必然提示缺件。"""
        metas = self.real_reports()
        if slug not in metas:
            raise NotFound(f"真实年报 {slug} 不存在（先运行 scripts/fetch_real_reports.py）")
        m = metas[slug]
        path = config.REAL_DIR / slug / (m["excerpt_pdf"] if fmt == "pdf" else m["excerpt_txt"])
        pages = read_pages(path)
        code = next((x for p in pages for x in re.findall(r"统一社会信用代码\s*[：:]?\s*([0-9A-Z]{18})", p.text)), "")
        app = self.create_application({"company_name": m["name"], "credit_code": code or "000000000000000000",
                                       "product_type": "公开年报演示（非真实申请）", "amount_wan": "100000.00",
                                       "term_months": 12, "guarantee_type": "信用", "apply_date": f"{m['year'] + 1}-10-15"}, actor)
        self.add_material(app["id"], path, path.name, actor, doc_type="financial_statement",
                          source_note=f"巨潮资讯网公开年报节选 {m['url']}")
        return self.get_application(app["id"])

    def add_sample_supplement(self, app_id: int, key: str, actor: str, fmt: str = "pdf",
                              expected_version: int | None = None) -> list[dict]:
        self.check_access(app_id, actor, "material.upload")
        man = self.samples()
        if key not in man or not man[key].get("supplement_files"):
            raise NotFound(f"样例 {key} 无补件包")
        out = []
        for f in man[key]["supplement_files"]:
            path = config.SAMPLES_DIR / key / "supplement" / fmt / f"{f}.{fmt}"
            out.append(self.add_material(app_id, path, path.name, actor, source_note="sample 补件包", replace=True,
                                         expected_version=expected_version if not out else None))
        return out
