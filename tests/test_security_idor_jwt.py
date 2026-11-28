"""JWT 登录 + 水平越权（IDOR）：客户经理只能操作自己名下申请单；审批岗可见全部但仍受纵向权限限制。"""
import json

import jwt as pyjwt
import pytest

from src import config
from src.security.auth import (create_access_token, decode_access_token, AuthError, hash_password, verify_password)
from tests.conftest import login_headers


def _create(client, H, sample="A_huaheng"):
    return client.post("/api/applications/from-sample", json={"sample": sample}, headers=H).json()["id"]


# ------------------------------------------------------------------ JWT / 口令
def test_password_hash_roundtrip():
    h = hash_password("s3cret", iterations=1000)
    assert h.startswith("pbkdf2_sha256$1000$") and "s3cret" not in h
    assert verify_password("s3cret", h) and not verify_password("wrong", h)
    assert not verify_password("x", None) and not verify_password("x", "garbage")
    assert hash_password("s3cret", iterations=1000) != h   # 随机盐


def test_login_success_and_claims(client):
    r = client.post("/api/auth/login", json={"username": "user:officer_li", "password": "officer123"})
    assert r.status_code == 200
    d = r.json()
    assert d["token_type"] == "bearer" and d["user"]["role"] == "客户经理" and d["expires_in"] > 0
    claims = decode_access_token(d["access_token"])
    assert claims["sub"] == "user:officer_li" and claims["role"] == "客户经理" and claims["jti"]
    me = client.get("/api/me", headers={"Authorization": f"Bearer {d['access_token']}"}).json()
    assert me["username"] == "user:officer_li"


def test_login_failures_audited_without_password(client):
    for body in ({"username": "user:officer_li", "password": "wrongpass-123"},
                 {"username": "nobody", "password": "wrongpass-456"},
                 {"username": "user:eval_bot", "password": "anything"}):     # eval_bot 无口令，不能经 API 登录
        assert client.post("/api/auth/login", json=body).status_code == 401
    db = client.app.state.svc.db
    rows = db.query("SELECT action, detail_json FROM audit_log WHERE action IN ('login_failed','login_success')")
    assert [r["action"] for r in rows] == ["login_failed"] * 3
    blob = json.dumps(rows, ensure_ascii=False)
    assert "wrongpass" not in blob and "anything" not in blob


def test_expired_and_tampered_tokens_rejected(client):
    tok, _ = create_access_token("user:officer_li", "客户经理", expires_minutes=-1)
    assert client.get("/api/me", headers={"Authorization": f"Bearer {tok}"}).status_code == 401
    with pytest.raises(AuthError):
        decode_access_token(tok)
    good, _ = create_access_token("user:officer_li", "客户经理")
    assert client.get("/api/me", headers={"Authorization": f"Bearer {good[:-3]}xyz"}).status_code == 401
    # alg=none 伪造
    none_tok = pyjwt.encode({"sub": "user:approver_zhao", "exp": 9999999999}, key=None, algorithm="none")
    assert client.get("/api/me", headers={"Authorization": f"Bearer {none_tok}"}).status_code == 401


def test_token_role_claim_not_trusted(client):
    """令牌里的 role 不被信任：角色以库为准（令牌里写审批岗也不能提权）。"""
    tok = pyjwt.encode({"sub": "user:officer_li", "role": "审批岗", "exp": 9999999999}, config.JWT_SECRET, algorithm="HS256")
    h = {"Authorization": f"Bearer {tok}"}
    assert client.get("/api/me", headers=h).json()["role"] == "客户经理"
    assert client.get("/api/analytics", headers=h).status_code == 403


def test_demo_users_switch(client, monkeypatch):
    users = client.get("/api/demo-users").json()
    assert {u["username"] for u in users} == {"user:officer_li", "user:officer_wang", "user:approver_zhao"}
    assert all(u["demo_password"] and "token" not in u for u in users)
    monkeypatch.setattr(config, "DEMO_AUTH_ENABLED", False)
    assert client.get("/api/demo-users").status_code == 404


# ------------------------------------------------------------------ 水平越权（IDOR）
def test_officer_list_is_isolated(client, H, W, A):
    aid = _create(client, H)
    assert aid in [a["id"] for a in client.get("/api/applications", headers=H).json()]
    assert aid not in [a["id"] for a in client.get("/api/applications", headers=W).json()]
    assert aid in [a["id"] for a in client.get("/api/applications", headers=A).json()]   # 审批岗可见全部


def test_other_officer_blocked_on_every_endpoint(client, H, W):
    aid = _create(client, H)
    mats = client.get(f"/api/applications/{aid}/materials", headers=H).json()
    mid = mats[0]["id"]
    files = {"file": ("x.txt", "=== 第1页 ===\n营业执照\n".encode(), "text/plain")}
    calls = [
        ("GET", f"/api/applications/{aid}", {}),
        ("GET", f"/api/applications/{aid}?reveal=1", {}),
        ("PATCH", f"/api/applications/{aid}", {"json": {"amount_wan": "1"}}),
        ("DELETE", f"/api/applications/{aid}", {}),
        ("GET", f"/api/applications/{aid}/materials", {}),
        ("POST", f"/api/applications/{aid}/materials", {"files": files}),
        ("DELETE", f"/api/applications/{aid}/materials/{mid}", {}),
        ("GET", f"/api/applications/{aid}/materials/{mid}/pages/1", {}),
        ("POST", f"/api/applications/{aid}/materials/sample-supplement", {"json": {"sample": "B_jianglan"}}),
        ("POST", f"/api/applications/{aid}/precheck", {}),
        ("GET", f"/api/applications/{aid}/precheck", {}),
        ("POST", f"/api/applications/{aid}/transition", {"json": {"to": "auto_precheck"}}),
        ("POST", f"/api/applications/{aid}/ask", {"json": {"question": "借款用途是什么"}}),
        ("GET", f"/api/applications/{aid}/audit", {}),
    ]
    for method, url, kw in calls:
        r = client.request(method, url, headers=W, **kw)
        assert r.status_code == 403, (method, url, r.status_code, r.text)
        assert r.json()["error"] == "forbidden" and r.json()["reason"] == "owner_mismatch", (method, url)
    # 被拦的请求没有任何副作用
    a = client.get(f"/api/applications/{aid}", headers=H).json()
    assert a["status"] == "received" and a["amount_wan"] != "1.00"
    audit = client.get(f"/api/applications/{aid}/audit", headers=H).json()
    denied = [x for x in audit if x["action"] == "permission_denied"]
    assert len(denied) == len(calls)
    assert all(d["actor"] == "user:officer_wang" and d["actor_role"] == "客户经理"
               and d["detail"]["reason"] == "owner_mismatch" and d["detail"]["owner"] == "user:officer_li" for d in denied)
    assert not any(x["action"] in ("reveal_sensitive", "view_evidence", "ask_material") for x in audit)


def test_nonexistent_application_is_404_not_leak(client, W):
    assert client.get("/api/applications/99999", headers=W).status_code == 404


def test_service_layer_blocks_idor_without_api(svc):
    from src.security.auth import Forbidden
    aid = svc.create_from_sample("A_huaheng", "user:officer_li")["id"]
    for fn in (lambda: svc.update_application(aid, {"amount_wan": "1"}, "user:officer_wang"),
               lambda: svc.precheck(aid, "user:officer_wang"),
               lambda: svc.transition(aid, "auto_precheck", "user:officer_wang"),
               lambda: svc.delete_application(aid, "user:officer_wang"),
               lambda: svc.ask(aid, "借款用途是什么", "user:officer_wang"),
               lambda: svc.add_sample_supplement(aid, "B_jianglan", "user:officer_wang")):
        with pytest.raises(Forbidden) as ei:
            fn()
        assert ei.value.reason_code == "owner_mismatch"
    assert svc.get_application(aid)["status"] == "received"
    # 本人与 system 正常
    assert svc.precheck(aid, "user:officer_li")["outcome"] == "pending_review"


def test_approver_sees_all_but_keeps_vertical_limits(client, H, W, A):
    aid = _create(client, H)
    assert client.post(f"/api/applications/{aid}/precheck", headers=H).json()["outcome"] == "pending_review"
    assert client.get(f"/api/applications/{aid}", headers=A).status_code == 200
    assert client.get(f"/api/applications/{aid}/audit", headers=A).status_code == 200
    assert client.post(f"/api/applications/{aid}/ask", json={"question": "借款用途是什么"}, headers=A).status_code == 200
    # 审批岗不能预审 / 上传（纵向权限仍生效，reason=role_forbidden）
    r = client.post(f"/api/applications/{aid}/precheck", headers=A)
    assert r.status_code == 403 and r.json()["reason"] == "role_forbidden"
    # 他人（客户经理 王）不能替审批；审批岗可以确认别人名下的申请单
    assert client.post(f"/api/applications/{aid}/transition", json={"to": "confirmed", "reason": "x"}, headers=W).status_code == 403
    r = client.post(f"/api/applications/{aid}/transition", json={"to": "confirmed", "reason": "核实无误"}, headers=A)
    assert r.status_code == 200 and r.json()["application"]["status"] == "confirmed"


def test_own_officer_cannot_self_approve_reason_is_role(client, H):
    aid = _create(client, H)
    client.post(f"/api/applications/{aid}/precheck", headers=H)
    r = client.post(f"/api/applications/{aid}/transition", json={"to": "confirmed", "reason": "自批"}, headers=H)
    assert r.status_code == 403 and r.json()["reason"] == "role_forbidden"
