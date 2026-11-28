"""API 端到端：收单 → 非法迁移被拒 → 预审(待补件) → 补件 → 再预审(待人工) → 人工确认；全程审计。身份一律用 JWT（见 conftest.login_headers）。"""


def test_full_flow(client, H, A):
    r = client.post("/api/applications/from-sample", json={"sample": "B_jianglan"}, headers=H)
    assert r.status_code == 201
    app = r.json()
    aid = app["id"]
    assert app["status"] == "received"

    r = client.post(f"/api/applications/{aid}/transition", json={"to": "confirmed", "reason": "x"}, headers=H)
    assert r.status_code == 409 and r.json()["error"] == "illegal_transition"

    pc = client.post(f"/api/applications/{aid}/precheck", headers=H).json()
    assert pc["outcome"] == "need_supplement"
    assert "FIN-001@2025" in pc["summary"]["blocking"]
    assert set(pc["summary"]["checklist_missing_or_invalid"]) == {"DOC-GUA", "DOC-CRA"}

    # 待补件状态下不能直接确认
    assert client.post(f"/api/applications/{aid}/transition", json={"to": "confirmed", "reason": "x"}, headers=H).status_code == 409

    # 证据查看会写审计
    fin = next(x for x in pc["rules"] if x["rule_id"] == "FIN-001" and x["status"] == "hit")
    ev = fin["evidence"][0]
    page = client.get(f"/api/applications/{aid}/materials/{ev['material_id']}/pages/{ev['page']}", headers=H).json()
    assert "资产负债表" in page["text"]

    sup = client.post(f"/api/applications/{aid}/materials/sample-supplement", json={"sample": "B_jianglan"}, headers=H)
    assert sup.status_code == 201 and len(sup.json()) == 3
    pc2 = client.post(f"/api/applications/{aid}/transition", json={"to": "auto_precheck"}, headers=H).json()["precheck"]
    assert pc2["outcome"] == "pending_review"
    assert pc2["summary"]["blocking"] == [] and "RISK-001@2025" in pc2["summary"]["risk_flags"]

    # 客户经理不能做审批决策：403（并留痕）
    r = client.post(f"/api/applications/{aid}/transition", json={"to": "confirmed", "reason": "自己批自己"}, headers=H)
    assert r.status_code == 403 and r.json()["error"] == "forbidden"
    assert client.get(f"/api/applications/{aid}", headers=H).json()["status"] == "pending_review"
    # 审批岗：人工确认必须写意见
    assert client.post(f"/api/applications/{aid}/transition", json={"to": "confirmed"}, headers=A).status_code == 409
    r = client.post(f"/api/applications/{aid}/transition", json={"to": "confirmed", "reason": "补件齐全；营收下滑已电话核实"}, headers=A)
    assert r.json()["application"]["status"] == "confirmed"

    # 终态不可改申请要素、不可增材料
    assert client.patch(f"/api/applications/{aid}", json={"amount_wan": "900"}, headers=H).status_code == 409

    audit = client.get(f"/api/applications/{aid}/audit", headers=A).json()
    actions = [a["action"] for a in audit]
    rej = [a for a in audit if a["action"] == "transition_rejected"]
    assert len(rej) == 3  # 未预审直接确认 / 待补件直接确认 / 确认不填意见，都留痕
    assert rej[0]["detail"]["from"] == "received" and rej[0]["detail"]["to"] == "confirmed"
    for need in ["create_application", "upload_material", "state_transition", "rule_hit", "checklist_issue",
                 "precheck_completed", "view_evidence", "replace_material"]:
        assert need in actions, need
    trans = [(a["detail"]["from"], a["detail"]["to"], a["actor"]) for a in audit if a["action"] == "state_transition"]
    assert trans == [("received", "auto_precheck", "user:officer_li"), ("auto_precheck", "need_supplement", "system"),
                     ("need_supplement", "auto_precheck", "user:officer_li"), ("auto_precheck", "pending_review", "system"),
                     ("pending_review", "confirmed", "user:approver_zhao")]
    roles = {a["actor"]: a["actor_role"] for a in audit}
    assert roles["user:officer_li"] == "客户经理" and roles["user:approver_zhao"] == "审批岗" and roles["system"] == "系统"
    denied = [a for a in audit if a["action"] == "permission_denied"]
    assert len(denied) == 1 and denied[0]["actor"] == "user:officer_li" and denied[0]["actor_role"] == "客户经理"


def test_crud_and_upload(client, H):
    body = {"company_name": "测试科技有限公司", "credit_code": "91330100MA2TEST01X", "amount_wan": "300",
            "term_months": 12, "guarantee_type": "信用", "apply_date": "2026-11-01"}
    a = client.post("/api/applications", json=body, headers=H).json()
    assert a["amount_wan"] == "300.00"
    assert client.post("/api/applications", json={**body, "credit_code": "bad"}, headers=H).status_code == 422
    p = client.patch(f"/api/applications/{a['id']}", json={"amount_wan": "350.5"}, headers=H).json()
    assert p["amount_wan"] == "350.50"
    txt = "=== 第1页 ===\n营业执照\n统一社会信用代码：91330100MA2TEST01X\n名称：测试科技有限公司\n营业期限：2020-01-01 至 长期\n"
    r = client.post(f"/api/applications/{a['id']}/materials", files={"file": ("lic.txt", txt.encode(), "text/plain")}, headers=H)
    assert r.status_code == 201 and r.json()["doc_type"] == "business_license"
    # 重复上传同一内容被拒
    r2 = client.post(f"/api/applications/{a['id']}/materials", files={"file": ("lic.txt", txt.encode(), "text/plain")}, headers=H)
    assert r2.status_code == 409
    assert client.post(f"/api/applications/{a['id']}/materials", files={"file": ("x.exe", b"MZ", "application/octet-stream")}, headers=H).status_code == 415
    pc = client.post(f"/api/applications/{a['id']}/precheck", headers=H).json()
    assert pc["outcome"] == "need_supplement"
    assert client.delete(f"/api/applications/{a['id']}", headers=H).status_code == 409  # 已入流程不可删
    b = client.post("/api/applications", json=body, headers=H).json()
    assert client.delete(f"/api/applications/{b['id']}", headers=H).status_code == 204
    assert client.get(f"/api/applications/{b['id']}", headers=H).status_code == 404


def test_unauthenticated_rejected(client):
    body = {"sample": "A_huaheng"}
    assert client.post("/api/applications/from-sample", json=body).status_code == 401
    assert client.post("/api/applications/from-sample", json=body, headers={"Authorization": "Bearer forged"}).status_code == 401
    assert client.post("/api/applications/from-sample", json=body, headers={"Authorization": "Basic abc"}).status_code == 401
    # 用错误密钥签的 JWT
    import jwt as pyjwt
    forged = pyjwt.encode({"sub": "user:officer_li", "exp": 9999999999}, "x" * 40, algorithm="HS256")
    assert client.post("/api/applications/from-sample", json=body, headers={"Authorization": f"Bearer {forged}"}).status_code == 401
    # 旧的静态 X-Token / X-Actor 头不再被信任
    assert client.post("/api/applications/from-sample", json=body, headers={"X-Token": "demo-officer-li"}).status_code == 401
    assert client.post("/api/applications/from-sample", json=body, headers={"X-Actor": "user:x"}).status_code == 401


def test_ui_served_without_cdn(client):
    html = client.get("/").text
    assert "/static/app.js" in html and "cdn" not in html.lower() and "http" not in html.replace("http-equiv", "")
    assert client.get("/static/app.js").status_code == 200
