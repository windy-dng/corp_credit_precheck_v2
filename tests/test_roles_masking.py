"""角色权限（客户经理 / 审批岗）与敏感信息脱敏。"""
import json
import logging

import pytest

from src.security.auth import Forbidden
from src.security.masking import MaskingFilter, mask_credit_code, mask_name, mask_obj, mask_text


def _to_pending(client, OFF):
    """A_huaheng 一次预审即进入待人工确认。"""
    aid = client.post("/api/applications/from-sample", json={"sample": "A_huaheng"}, headers=OFF).json()["id"]
    pc = client.post(f"/api/applications/{aid}/precheck", headers=OFF).json()
    assert pc["outcome"] == "pending_review"
    return aid


@pytest.mark.parametrize("to", ["confirmed", "rejected", "need_supplement"])
def test_officer_cannot_decide(client, OFF, APP, to):
    aid = _to_pending(client, OFF)
    r = client.post(f"/api/applications/{aid}/transition", json={"to": to, "reason": "x"}, headers=OFF)
    assert r.status_code == 403
    assert client.get(f"/api/applications/{aid}", headers=OFF).json()["status"] == "pending_review"
    r = client.post(f"/api/applications/{aid}/transition", json={"to": to, "reason": "核实无误"}, headers=APP)
    assert r.status_code == 200 and r.json()["application"]["status"] == to


def test_approver_cannot_create_upload_or_precheck(client, OFF, APP):
    assert client.post("/api/applications/from-sample", json={"sample": "A_huaheng"}, headers=APP).status_code == 403
    aid = client.post("/api/applications/from-sample", json={"sample": "A_huaheng"}, headers=OFF).json()["id"]
    assert client.post(f"/api/applications/{aid}/precheck", headers=APP).status_code == 403
    files = {"file": ("x.txt", "=== 第1页 ===\n营业执照\n".encode(), "text/plain")}
    assert client.post(f"/api/applications/{aid}/materials", files=files, headers=APP).status_code == 403
    audit = client.get(f"/api/applications/{aid}/audit", headers=APP).json()
    denied = [a for a in audit if a["action"] == "permission_denied"]
    assert {d["detail"]["attempted"] for d in denied} == {"precheck.run", "material.upload"}
    assert all(d["actor"] == "user:approver_zhao" and d["actor_role"] == "审批岗" for d in denied)


def test_service_layer_blocks_decision_without_api(svc):
    """绕过 API 直接调 service，审批类迁移同样被拦。"""
    aid = svc.create_from_sample("A_huaheng", "user:officer_li")["id"]
    svc.precheck(aid, "user:officer_li")
    with pytest.raises(Forbidden):
        svc.transition(aid, "confirmed", "user:officer_li", "x")
    with pytest.raises(Forbidden):
        svc.transition(aid, "confirmed", "user:unknown", "x")
    assert svc.transition(aid, "confirmed", "user:approver_zhao", "ok")["application"]["status"] == "confirmed"
    log = svc.audit_log(aid)
    assert [a["actor_role"] for a in log if a["action"] == "permission_denied"] == ["客户经理", "未登记"]


def test_every_audit_row_has_actor_and_role(client, OFF, APP):
    aid = _to_pending(client, OFF)
    client.post(f"/api/applications/{aid}/ask", json={"question": "借款用途是什么"}, headers=APP)
    client.post(f"/api/applications/{aid}/transition", json={"to": "confirmed", "reason": "ok"}, headers=APP)
    rows = client.get(f"/api/applications/{aid}/audit", headers=APP).json()
    assert rows and all(r["actor"] and r["actor_role"] in ("客户经理", "审批岗", "系统") for r in rows)


# ---------------------------------------------------------------- 脱敏
def test_mask_functions():
    assert mask_credit_code("91330106MA2H8K3Q1A") == "9133**********3Q1A"
    assert mask_name("华衡精密机械有限公司") == "华衡****有限公司"
    assert mask_name("张三丰") == "张**"
    t = mask_text("代码 91330106MA2H8K3Q1A，身份证 330106198805121234，手机 13812345678，金额 113,900,461,797.94 元")
    assert "91330106MA2H8K3Q1A" not in t and "330106198805121234" not in t and "13812345678" not in t
    assert "9133**********3Q1A" in t and "138****5678" in t and "113,900,461,797.94" in t   # 金额不受影响
    assert mask_obj({"company_name": "华衡精密机械有限公司", "x": ["手机13812345678"]}) == \
        {"company_name": "华衡****有限公司", "x": ["手机138****5678"]}


def test_api_responses_masked_and_reveal_audited(client, OFF):
    aid = client.post("/api/applications/from-sample", json={"sample": "A_huaheng"}, headers=OFF).json()["id"]
    a = client.get(f"/api/applications/{aid}", headers=OFF).json()
    assert a["credit_code"] == "9133**********3Q1A" and a["company_name"] == "华衡****有限公司"
    lst = client.get("/api/applications", headers=OFF).json()
    assert all("*" in x["credit_code"] for x in lst)
    mats = client.get(f"/api/applications/{aid}/materials", headers=OFF).json()
    lic = next(m for m in mats if m["doc_type"] == "business_license")
    page = client.get(f"/api/applications/{aid}/materials/{lic['id']}/pages/1", headers=OFF).json()
    assert "91330106MA2H8K3Q1A" not in json.dumps(page, ensure_ascii=False)
    assert "华衡精密机械有限公司" not in json.dumps(page, ensure_ascii=False)
    full = client.get(f"/api/applications/{aid}?reveal=1", headers=OFF).json()
    assert full["credit_code"] == "91330106MA2H8K3Q1A"
    audit = client.get(f"/api/applications/{aid}/audit", headers=OFF).json()
    assert any(r["action"] == "reveal_sensitive" and r["actor"] == "user:officer_li" for r in audit)
    blob = json.dumps(audit, ensure_ascii=False)
    assert "91330106MA2H8K3Q1A" not in blob and "华衡精密机械有限公司" not in blob   # 审计落库即脱敏


def test_audit_detail_masked_at_rest(svc):
    aid = svc.create_from_sample("A_huaheng", "user:officer_li")["id"]
    raw = svc.db.query("SELECT detail_json FROM audit_log WHERE app_id=?", (aid,))
    blob = "".join(r["detail_json"] for r in raw)
    assert "91330106MA2H8K3Q1A" not in blob and "华衡精密机械有限公司" not in blob


def test_log_filter_masks(caplog):
    lg = logging.getLogger("precheck.test")
    lg.addFilter(MaskingFilter())
    with caplog.at_level(logging.INFO, logger="precheck.test"):
        lg.info("客户 %s 手机 %s", "91330106MA2H8K3Q1A", "13812345678")
    assert "91330106MA2H8K3Q1A" not in caplog.text and "13812345678" not in caplog.text
    assert "9133**********3Q1A" in caplog.text


def test_analytics_approver_only(client, OFF, APP):
    _to_pending(client, OFF)
    assert client.get("/api/analytics", headers=OFF).status_code == 403
    r = client.get("/api/analytics", headers=APP).json()
    assert r["status_distribution"]["rows"][0]["n"] >= 1
    assert r["permission_denied"]["rows"][0]["actor"] == "user:officer_li"
