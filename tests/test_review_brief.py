"""Week 3 可溯源人工复核简报草稿测试（零网络 Mock，覆盖确定性生成、脱敏受控 LLM、锚点/数字/合规硬剔除与 IDOR）。"""
from __future__ import annotations

import json

import httpx
import pytest

from src.db.database import Database
from src.llm.client import OpenAICompatClient
from src.rag.review_brief import BRIEF_DISCLAIMER, verify_and_sanitize_brief
from src.workflow.service import Conflict, PrecheckService
from tests.conftest import AS_OF, login_headers


def _mock_client(replies: list[dict | int], captured: list[dict] | None = None) -> OpenAICompatClient:
    queue = list(replies)

    def handler(request: httpx.Request) -> httpx.Response:
        raw = request.content.decode("utf-8")
        if captured is not None:
            captured.append({"url": str(request.url), "raw_body": raw})
        nxt = queue.pop(0) if queue else 500
        if isinstance(nxt, int):
            return httpx.Response(nxt, text="upstream error")
        return httpx.Response(200, json=nxt)

    return OpenAICompatClient(
        base_url="https://api.deepseek.com/v1",
        api_key="sk-brief-secret",
        model="deepseek-chat",
        transport=httpx.MockTransport(handler),
    )


def _reply(obj: dict, served_model: str = "deepseek-flash") -> dict:
    return {
        "model": served_model,
        "choices": [{"message": {"role": "assistant", "content": json.dumps(obj, ensure_ascii=False)}}],
        "usage": {"prompt_tokens": 300, "completion_tokens": 180, "total_tokens": 480},
    }


def test_review_brief_requires_precheck_first(svc):
    aid = svc.create_from_sample("B_jianglan", "user:officer_li")["id"]
    with pytest.raises(Conflict):
        svc.review_brief(aid, "user:officer_li")


def test_deterministic_review_brief_has_valid_anchors_and_disclaimer(svc):
    aid = svc.create_from_sample("B_jianglan", "user:officer_li")["id"]
    svc.precheck(aid, "user:officer_li")
    b = svc.review_brief(aid, "user:officer_li", strategy="deterministic")
    assert b["strategy"] == "deterministic" and b["outcome"] == "need_supplement"
    assert b["disclaimer"] == BRIEF_DISCLAIMER
    assert b["verification"]["ok"] is True
    blocking_anchors = {a for it in b["blocking_items"] for a in it["anchors"]}
    assert {"DOC-GUA", "DOC-CRA", "FIN-001", "FIN-010"} <= blocking_anchors
    risk_anchors = {a for it in b["risk_points"] for a in it["anchors"]}
    assert {"RISK-001", "RISK-003"} <= risk_anchors
    assert b["verification_questions"]
    # FIN-001 条目必须附带可点击页码证据
    fin001_item = next(it for it in b["blocking_items"] if "FIN-001" in it["anchors"])
    assert fin001_item["evidence"] and fin001_item["evidence"][0]["page"] >= 1


def test_clean_application_skips_llm_to_save_tokens(tmp_path):
    captured: list[dict] = []
    svc = PrecheckService(
        Database(tmp_path / "t.db"), tmp_path / "up", as_of=AS_OF,
        llm_client=_mock_client([], captured=captured),
    )
    aid = svc.create_from_sample("A_huaheng", "user:officer_li")["id"]
    svc.precheck(aid, "user:officer_li")
    b = svc.review_brief(aid, "user:officer_li", strategy="llm_controlled")
    assert b["outcome"] == "pending_review" and b["blocking_items"] == [] and b["risk_points"] == []
    assert len(captured) == 0   # 无任何缺件与命中规则，不浪费 LLM 调用


def test_controlled_llm_review_brief_masks_outbound_and_records_served_model(tmp_path):
    captured: list[dict] = []
    valid_json = {
        "executive_summary": "[APPLICANT_COMPANY] 本批次预审结论为待补件，存在 2 项缺件及资产负债表勾稽不平（差额 -120.00 万元）。",
        "blocking_items": [
            {"title": "资产负债表不平", "detail": "2025年资产总计 8,800.00 万元与负债加权益 8,920.00 万元相差 -120.00 万元。", "anchors": ["FIN-001"]},
            {"title": "缺少担保函与征信授权书", "detail": "需补充保证担保函及征信授权书。", "anchors": ["DOC-GUA", "DOC-CRA"]},
            # 下面三条故意注入异常：分别验证无合法锚点 / 编造数字 / 授信越界结论均会被自动剔除
            {"title": "虚构违规项", "detail": "不存在的规则命中。", "anchors": ["FIN-999"]},
            {"title": "编造金额项", "detail": "虚构差额 7,777.77 万元。", "anchors": ["FIN-001"]},
            {"title": "越界结论项", "detail": "鉴于报表问题，建议拒贷并拒绝授信。", "anchors": ["FIN-001"]},
        ],
        "risk_points": [
            {"title": "营收大幅下滑", "detail": "2025年营收同比下降 42.9%，且由盈转亏。", "anchors": ["RISK-001", "RISK-003"]},
        ],
        "verification_questions": [
            {"question": "请核实 2025 年资产负债表差额 -120.00 万元产生原因，并确认更正版审计报告。", "basis": "FIN-001 命中", "anchors": ["FIN-001"]},
        ],
    }
    svc = PrecheckService(
        Database(tmp_path / "t.db"), tmp_path / "up", as_of=AS_OF,
        llm_client=_mock_client([_reply(valid_json, served_model="deepseek-flash")], captured=captured),
    )
    aid = svc.create_from_sample("B_jianglan", "user:officer_li")["id"]
    svc.precheck(aid, "user:officer_li")
    b = svc.review_brief(aid, "user:officer_li", strategy="llm_controlled")

    # 出站报文零明文公司名与信用代码
    assert len(captured) == 1
    assert "江岚新材料科技有限公司" not in captured[0]["raw_body"]
    assert "[APPLICANT_COMPANY]" in captured[0]["raw_body"]
    assert "91330106" not in captured[0]["raw_body"]

    # 校验与净化统计精确
    assert b["strategy"] == "llm_controlled" and b["verification"]["ok"] is True
    assert b["verification"]["dropped_unanchored"] == 1
    assert b["verification"]["dropped_number_mismatch"] == 1
    assert b["verification"]["dropped_policy"] == 1
    assert len(b["blocking_items"]) == 2
    assert b["diagnostics"]["requested_model"] == "deepseek-chat"
    assert b["diagnostics"]["served_model"] == "deepseek-flash"

    # 审计落库 llm_call + generate_review_brief，且区分 requested_model / served_model
    audit = svc.audit_log(aid)
    llm_row = next(r for r in audit if r["action"] == "llm_call" and r["detail"]["purpose"] == "review_brief")
    assert llm_row["detail"]["requested_model"] == "deepseek-chat"
    assert llm_row["detail"]["served_model"] == "deepseek-flash"
    assert llm_row["detail"]["masked"] is True and llm_row["detail"]["verified"] is True
    assert any(r["action"] == "generate_review_brief" and r["detail"]["blocking_count"] == 2 for r in audit)


def test_review_brief_policy_violation_in_summary_falls_back_cleanly(tmp_path):
    bad_summary = {
        "executive_summary": "综合来看建议批贷 800 万元并予以授信。",
        "blocking_items": [{"title": "x", "detail": "差额 -120.00 万元", "anchors": ["FIN-001"]}],
        "risk_points": [],
        "verification_questions": [],
    }
    svc = PrecheckService(
        Database(tmp_path / "t.db"), tmp_path / "up", as_of=AS_OF,
        llm_client=_mock_client([_reply(bad_summary)]),
    )
    aid = svc.create_from_sample("B_jianglan", "user:officer_li")["id"]
    svc.precheck(aid, "user:officer_li")
    b = svc.review_brief(aid, "user:officer_li", strategy="llm_controlled")
    assert b["strategy"] == "deterministic"
    assert b["diagnostics"]["fallback_from_llm"] == "brief_policy_blocked"
    assert "建议批贷" not in b["executive_summary"]


def test_api_review_brief_idor_and_masking(tmp_path):
    from fastapi.testclient import TestClient
    from src.api.main import create_app

    svc = PrecheckService(Database(tmp_path / "t.db"), tmp_path / "up", as_of=AS_OF)
    client = TestClient(create_app(svc))
    h_li = login_headers(client, "user:officer_li", "officer123")
    h_wang = login_headers(client, "user:officer_wang", "officer123")
    h_apr = login_headers(client, "user:approver_zhao", "approver123")

    aid = client.post("/api/applications/from-sample", json={"sample": "B_jianglan"}, headers=h_li).json()["id"]
    # 预审前调用返回 409
    assert client.post(f"/api/applications/{aid}/review-brief", json={"strategy": "deterministic"}, headers=h_li).status_code == 409
    client.post(f"/api/applications/{aid}/precheck", headers=h_li)

    # 水平越权：客户经理王无法为李的申请单生成简报 → 403 owner_mismatch
    r_idor = client.post(f"/api/applications/{aid}/review-brief", json={"strategy": "deterministic"}, headers=h_wang)
    assert r_idor.status_code == 403 and r_idor.json()["reason"] == "owner_mismatch"

    # 审批岗可以正常生成并看到脱敏后的结构化简报
    r_ok = client.post(f"/api/applications/{aid}/review-brief", json={"strategy": "deterministic"}, headers=h_apr)
    assert r_ok.status_code == 200
    body = r_ok.json()
    assert body["disclaimer"] == BRIEF_DISCLAIMER and len(body["blocking_items"]) >= 3
    assert "江岚新材料科技有限公司" not in r_ok.text
