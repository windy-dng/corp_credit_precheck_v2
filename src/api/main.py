"""FastAPI 接入层：登录、申请单 CRUD、材料上传/登记、预审、状态迁移、材料问答、审计日志、SQL 统计；托管本地 UI（无 CDN）。

身份：POST /api/auth/login 换取 JWT，之后请求头 Authorization: Bearer <jwt>；角色 = 客户经理 / 审批岗。
- 纵向越权：角色不符 → 403（reason=role_forbidden），写 permission_denied 审计；审批类状态迁移在 service 层再校验一次。
- 横向越权：客户经理只能操作自己创建的申请单 → 403（reason=owner_mismatch），同样写 permission_denied 审计。
- 并发：写接口可带 expected_version（乐观锁），版本落后 → 409 version_conflict。
- 响应默认脱敏（信用代码/证件号/手机号/客户名）；GET 申请单带 reveal=1 才返回明文，且写 reveal_sensitive 审计。
"""
from __future__ import annotations

import logging
import shutil
import tempfile
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from src import config
from src.analytics import run_analytics
from src.materials.checklist import load_checklist
from src.security.auth import (DEMO_PASSWORDS, AuthError, Forbidden, allowed, create_access_token,
                               decode_access_token, verify_password)
from src.security.masking import MaskingFilter, mask_obj
from src.rules.engine import catalog, load_rules_config
from src.db.database import Database
from src.workflow.service import Conflict, NotFound, PrecheckService, VersionConflict
from src.workflow.state_machine import LABELS, TRANSITIONS, IllegalTransition

UI_DIR = Path(__file__).resolve().parent.parent / "ui"
log = logging.getLogger("precheck")
_mask_filter = MaskingFilter()
for _name in ("precheck", "uvicorn", "uvicorn.access", "uvicorn.error"):
    logging.getLogger(_name).addFilter(_mask_filter)
DISCLAIMER = "模拟预审教学/作品集系统：材料为脱敏样例，未对接任何银行核心或征信系统，结果不构成授信意见。"


class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)


class ApplicationIn(BaseModel):
    company_name: str = Field(min_length=2, max_length=100)
    credit_code: str = Field(pattern=r"^[0-9A-Z]{18}$", description="18 位统一社会信用代码")
    product_type: str = "流动资金贷款"
    amount_wan: str = Field(description="申请金额（万元），字符串以保持 Decimal 精度")
    term_months: int = Field(ge=1, le=120)
    guarantee_type: Literal["信用", "保证", "抵押", "质押"]
    apply_date: str

    @field_validator("amount_wan")
    @classmethod
    def _amt(cls, v):
        try:
            d = Decimal(v.replace(",", ""))
        except InvalidOperation:
            raise ValueError("金额格式错误")
        if d <= 0:
            raise ValueError("金额须为正")
        return v

    @field_validator("apply_date")
    @classmethod
    def _date(cls, v):
        date.fromisoformat(v)
        return v


class ApplicationPatch(BaseModel):
    company_name: str | None = None
    credit_code: str | None = Field(default=None, pattern=r"^[0-9A-Z]{18}$")
    product_type: str | None = None
    amount_wan: str | None = None
    term_months: int | None = Field(default=None, ge=1, le=120)
    guarantee_type: Literal["信用", "保证", "抵押", "质押"] | None = None
    apply_date: str | None = None
    expected_version: int | None = Field(default=None, ge=1)


class TransitionIn(BaseModel):
    to: str
    reason: str = ""
    expected_version: int | None = Field(default=None, ge=1)


class PrecheckIn(BaseModel):
    expected_version: int | None = Field(default=None, ge=1)


class AskIn(BaseModel):
    question: str = Field(min_length=2, max_length=200)
    mode: Literal["hybrid", "bm25", "vector"] = "hybrid"
    strategy: Literal["auto", "deterministic", "llm_controlled"] = "auto"


class ReviewBriefIn(BaseModel):
    strategy: Literal["auto", "deterministic", "llm_controlled"] = "auto"
    run_id: int | None = None


class SampleIn(BaseModel):
    sample: str
    fmt: Literal["pdf", "txt"] = "pdf"
    skip: list[str] = []


def create_app(service: PrecheckService | None = None) -> FastAPI:
    svc = service or PrecheckService()
    app = FastAPI(title="对公信贷材料智能预审平台（模拟）", version="2.0.0", description=DISCLAIMER)
    app.state.svc = svc

    @app.exception_handler(NotFound)
    async def _nf(_, e):
        return JSONResponse(status_code=404, content={"detail": str(e)})

    @app.exception_handler(VersionConflict)
    async def _vc(_, e):
        return JSONResponse(status_code=409, content={"detail": str(e), "error": "version_conflict",
                                                      "expected_version": e.expected_version,
                                                      "current_version": e.current_version})

    @app.exception_handler(Conflict)
    async def _cf(_, e):
        return JSONResponse(status_code=409, content={"detail": str(e)})

    @app.exception_handler(IllegalTransition)
    async def _it(_, e):
        return JSONResponse(status_code=409, content={"detail": str(e), "error": "illegal_transition"})

    @app.exception_handler(Forbidden)
    async def _fb(_, e):
        return JSONResponse(status_code=403, content={"detail": str(e), "error": "forbidden", "role": e.role,
                                                      "reason": getattr(e, "reason_code", "role_forbidden")})

    def user_of(authorization: str | None) -> dict:
        scheme, _, tok = (authorization or "").partition(" ")
        if scheme.lower() != "bearer" or not tok.strip():
            raise HTTPException(401, "未登录：请先 POST /api/auth/login，并在请求头携带 Authorization: Bearer <token>",
                                headers={"WWW-Authenticate": "Bearer"})
        try:
            claims = decode_access_token(tok.strip())
        except AuthError as e:
            raise HTTPException(401, str(e), headers={"WWW-Authenticate": "Bearer"})
        u = svc.db.user_by_username(claims.get("sub", ""))
        if not u:
            raise HTTPException(401, "账号不存在或已停用", headers={"WWW-Authenticate": "Bearer"})
        return {"username": u["username"], "display_name": u["display_name"], "role": u["role"]}   # 角色以库为准

    def need(authorization: str | None, perm: str, app_id: int | None = None) -> str:
        """鉴权 + 角色校验（纵向）+ 申请单归属校验（横向，仅当带 app_id）；返回操作人用户名（写入审计 actor）。"""
        u = user_of(authorization)
        if not allowed(u["role"], perm):
            err = Forbidden(u["username"], u["role"], perm)
            svc.audit_denied(app_id, u["username"], perm, err)
            log.warning("permission_denied actor=%s role=%s perm=%s app=%s", u["username"], u["role"], perm, app_id)
            raise err
        if app_id is not None:
            svc.check_access(app_id, u["username"], perm)
        return u["username"]

    def M(obj, app_id: int | None = None):
        """响应脱敏：已知敏感字段 + 证件号/手机号/信用代码正则 + 本申请客户名。"""
        names = []
        if app_id is not None:
            r = svc.db.one("SELECT company_name FROM applications WHERE id=?", (app_id,))
            names = [r["company_name"]] if r else []
        return mask_obj(obj, names)

    # ---------------- 元信息 / 登录
    @app.get("/health")
    def health():
        return {"ok": True, "disclaimer": DISCLAIMER}

    @app.get("/api/meta")
    def meta():
        ls = config.llm_settings()
        llm_info = {
            "mode": ls["mode"],
            "model": ls["model"],
            "configured": bool(svc._effective_llm_client() is not None),
            "prompt_version": ls["prompt_version"],
        }
        return {"disclaimer": DISCLAIMER, "rules": catalog(), "rules_config": load_rules_config(),
                "checklist": load_checklist(), "status_labels": {k.value: v for k, v in LABELS.items()},
                "transitions": [{"from": a.value, "to": b.value, "by": sorted(w)} for (a, b), w in TRANSITIONS.items()],
                "llm": llm_info}

    @app.post("/api/auth/login")
    def login(body: LoginIn):
        u = svc.db.user_by_username(body.username)
        if not u or not verify_password(body.password, u["password_hash"]):
            with svc.db.tx() as c:
                Database.audit(c, body.username[:64], None, "login_failed", {"username": body.username[:64]})
            log.warning("login_failed username=%s", body.username[:64])
            raise HTTPException(401, "用户名或密码错误")
        tok, expires_in = create_access_token(u["username"], u["role"])
        with svc.db.tx() as c:
            Database.audit(c, u["username"], None, "login_success", {"role": u["role"]})
        return {"access_token": tok, "token_type": "bearer", "expires_in": expires_in,
                "user": {"username": u["username"], "display_name": u["display_name"], "role": u["role"]}}

    @app.get("/api/demo-users")
    def demo_users():
        """本地演示的快速登录入口（带演示口令；生产应设置 DEMO_AUTH_ENABLED=0 关闭）。"""
        if not config.DEMO_AUTH_ENABLED:
            raise HTTPException(404, "演示账号入口已关闭")
        rows = svc.db.query("SELECT username, display_name, role FROM users WHERE password_hash IS NOT NULL ORDER BY role, username")
        return [dict(r, demo_password=DEMO_PASSWORDS.get(r["username"], "")) for r in rows]

    @app.get("/api/me")
    def me(authorization: str | None = Header(default=None)):
        return user_of(authorization)

    @app.get("/api/samples")
    def samples():
        return mask_obj(svc.samples())

    # ---------------- 申请单 CRUD
    @app.post("/api/applications", status_code=201)
    def create(body: ApplicationIn, authorization: str | None = Header(default=None)):
        a = svc.create_application(body.model_dump(), need(authorization, "application.create"))
        return M(a, a["id"])

    @app.post("/api/applications/from-sample", status_code=201)
    def from_sample(body: SampleIn, authorization: str | None = Header(default=None)):
        a = svc.create_from_sample(body.sample, need(authorization, "application.create"), body.fmt, body.skip)
        return M(a, a["id"])

    @app.get("/api/applications")
    def list_apps(authorization: str | None = Header(default=None)):
        actor = need(authorization, "application.read")
        return [M(a, a["id"]) for a in svc.list_applications(actor)]

    @app.get("/api/applications/{app_id}")
    def get_app(app_id: int, reveal: bool = False, authorization: str | None = Header(default=None)):
        if reveal:
            actor = need(authorization, "sensitive.reveal", app_id)
            a = svc.get_application(app_id)
            with svc.db.tx() as c:
                Database.audit(c, actor, app_id, "reveal_sensitive", {"fields": ["company_name", "credit_code"]})
            return a
        need(authorization, "application.read", app_id)
        return M(svc.get_application(app_id), app_id)

    @app.patch("/api/applications/{app_id}")
    def patch_app(app_id: int, body: ApplicationPatch, authorization: str | None = Header(default=None)):
        actor = need(authorization, "application.update", app_id)
        data = body.model_dump(exclude_none=True)
        ev = data.pop("expected_version", None)
        return M(svc.update_application(app_id, data, actor, expected_version=ev), app_id)

    @app.delete("/api/applications/{app_id}", status_code=204)
    def delete_app(app_id: int, expected_version: int | None = None, authorization: str | None = Header(default=None)):
        svc.delete_application(app_id, need(authorization, "application.delete", app_id), expected_version)

    # ---------------- 材料
    @app.post("/api/applications/{app_id}/materials", status_code=201)
    async def upload(app_id: int, file: UploadFile = File(...), doc_type: str | None = Form(default=None),
                     replace: bool = Form(default=False), expected_version: int | None = Form(default=None),
                     authorization: str | None = Header(default=None)):
        actor = need(authorization, "material.upload", app_id)
        suffix = Path(file.filename or "x.txt").suffix.lower()
        if suffix not in {".pdf", ".txt", ".md"}:
            raise HTTPException(415, "仅支持 pdf / txt / md")
        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
            shutil.copyfileobj(file.file, tmp)
        try:
            return M(svc.add_material(app_id, Path(tmp.name), file.filename, actor, doc_type or None,
                                      source_note="用户上传", replace=replace, expected_version=expected_version), app_id)
        finally:
            Path(tmp.name).unlink(missing_ok=True)

    @app.post("/api/applications/{app_id}/materials/sample-supplement", status_code=201)
    def sample_supplement(app_id: int, body: SampleIn, authorization: str | None = Header(default=None)):
        return M(svc.add_sample_supplement(app_id, body.sample, need(authorization, "material.upload", app_id), body.fmt), app_id)

    @app.get("/api/applications/{app_id}/materials")
    def materials(app_id: int, authorization: str | None = Header(default=None)):
        need(authorization, "material.read", app_id)
        return M(svc.list_materials(app_id), app_id)

    @app.delete("/api/applications/{app_id}/materials/{mid}", status_code=204)
    def del_material(app_id: int, mid: int, expected_version: int | None = None,
                     authorization: str | None = Header(default=None)):
        svc.delete_material(app_id, mid, need(authorization, "material.delete", app_id), expected_version)

    @app.get("/api/applications/{app_id}/materials/{mid}/pages/{page}")
    def view_page(app_id: int, mid: int, page: int, purpose: str = "", authorization: str | None = Header(default=None)):
        return M(svc.view_page(app_id, mid, page, need(authorization, "material.read", app_id), purpose), app_id)

    # ---------------- 预审 / 状态
    @app.post("/api/applications/{app_id}/precheck")
    def precheck(app_id: int, body: PrecheckIn | None = None, authorization: str | None = Header(default=None)):
        actor = need(authorization, "precheck.run", app_id)
        return M(svc.precheck(app_id, actor, expected_version=body.expected_version if body else None), app_id)

    @app.get("/api/applications/{app_id}/precheck")
    def get_precheck(app_id: int, run_id: int | None = None, audit: bool = False,
                     authorization: str | None = Header(default=None)):
        """audit=1 时把「查看预审结果」记入审计日志（UI 在用户打开结果页时传入）。"""
        actor = need(authorization, "application.read", app_id)
        return M(svc.get_precheck(app_id, run_id, actor if audit else None), app_id)

    @app.post("/api/applications/{app_id}/transition")
    def transition(app_id: int, body: TransitionIn, authorization: str | None = Header(default=None)):
        # 发起/重新预审 = 客户经理；审批类迁移由 service 层按 DECISION_TRANSITIONS 校验审批岗（不符 → 403）
        perm = "precheck.run" if body.to == "auto_precheck" else "application.read"
        actor = need(authorization, perm, app_id)
        r = svc.transition(app_id, body.to, actor, body.reason, expected_version=body.expected_version)
        log.info("transition actor=%s app=%s to=%s", actor, app_id, body.to)
        return M(r, app_id)

    # ---------------- 问答 / 审计 / 统计
    @app.post("/api/applications/{app_id}/ask")
    def ask(app_id: int, body: AskIn, authorization: str | None = Header(default=None)):
        return M(svc.ask(app_id, body.question, need(authorization, "qa.ask", app_id), body.mode, body.strategy), app_id)

    @app.post("/api/applications/{app_id}/review-brief")
    def review_brief(app_id: int, body: ReviewBriefIn | None = None, authorization: str | None = Header(default=None)):
        actor = need(authorization, "application.read", app_id)
        b = body or ReviewBriefIn()
        return M(svc.review_brief(app_id, actor, strategy=b.strategy, run_id=b.run_id), app_id)

    @app.get("/api/applications/{app_id}/audit")
    def audit(app_id: int, authorization: str | None = Header(default=None)):
        need(authorization, "audit.read", app_id)
        return M(svc.audit_log(app_id), app_id)

    @app.get("/api/analytics")
    def analytics(authorization: str | None = Header(default=None)):
        """SQL 统计（审批岗）：见 docs/SQL_ANALYTICS.md。结果已脱敏。"""
        need(authorization, "analytics.read")
        return mask_obj(run_analytics(svc.db))

    # ---------------- UI（纯本地静态页，无任何外部 CDN）
    app.mount("/static", StaticFiles(directory=str(UI_DIR)), name="static")

    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(UI_DIR / "index.html")

    return app


app = create_app()
