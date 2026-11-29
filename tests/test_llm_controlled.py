"""Week 2 脱敏受控 LLM 架构全链路测试（零网络依赖，基于 httpx.MockTransport，CI 离线全绿）。

覆盖：
1. OutboundMasker 出站脱敏（证件号/信用代码/手机号/私营客户名占位替换，财务金额不受影响，证件永不回填）。
2. OpenAICompatClient 真实 HTTP 序列化层零敏感信息外泄 + 异常不泄露 API Key。
3. ToolExecutor 确定性工具层（Decimal 查数 / 24 条规则 / 同比与差额 / 混合检索）。
4. verify_llm_answer 五道后置硬校验（合规拦截 / 无效切片 / 编造引用 / 编造数字 / 千元误标万元）。
5. 前置门控短路（0 LLM 调用）、多轮工具调用闭环、幻觉 Fail-Closed 拦截、网络异常降级、API /meta 密钥隔离。
"""
from __future__ import annotations

import json
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import httpx
import pytest

from src.db.database import Database
from src.llm.client import LLMError, OpenAICompatClient
from src.llm.gateway import OutboundMasker
from src.rag.llm_qa import answer_controlled
from src.rag.retriever import Chunk, HybridIndex
from src.rag.tools import ToolExecutor
from src.rag.verifier import verify_llm_answer
from src.workflow.service import PrecheckService
from tests.conftest import AS_OF, login_headers


def _mock_client(replies: list[dict | int], captured: list[dict] | None = None) -> OpenAICompatClient:
    """构造基于 httpx.MockTransport 的零网络客户端；replies 每项为 OpenAI JSON 响应或 HTTP 错误状态码。"""
    queue = list(replies)

    def handler(request: httpx.Request) -> httpx.Response:
        raw_body = request.content.decode("utf-8")
        if captured is not None:
            captured.append({
                "url": str(request.url),
                "auth": request.headers.get("Authorization"),
                "raw_body": raw_body,
                "json": json.loads(raw_body),
            })
        nxt = queue.pop(0) if queue else 500
        if isinstance(nxt, int):
            return httpx.Response(nxt, text=f"upstream error {nxt}")
        return httpx.Response(200, json=nxt)

    return OpenAICompatClient(
        base_url="https://api.deepseek.com/v1",
        api_key="sk-test-secret-key-999",
        model="deepseek-chat",
        transport=httpx.MockTransport(handler),
    )


def _reply_text(content: str, prompt_tokens: int = 120, completion_tokens: int = 40) -> dict:
    return {
        "model": "deepseek-chat",
        "choices": [{"message": {"role": "assistant", "content": content}}],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        },
    }


def _reply_tool(call_id: str, name: str, args: dict) -> dict:
    return {
        "model": "deepseek-chat",
        "choices": [{
            "message": {
                "role": "assistant",
                "content": "",
                "tool_calls": [{
                    "id": call_id,
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)},
                }],
            }
        }],
        "usage": {"prompt_tokens": 100, "completion_tokens": 25, "total_tokens": 125},
    }


# ------------------------------------------------------------------ 1. 出站脱敏网关
def test_outbound_masker_redacts_pii_and_keeps_financial_amounts():
    m = OutboundMasker(company_name="江岚新材料科技有限公司", extra_names=["张三丰"], mask_company=True)
    raw = (
        "申请人：江岚新材料科技有限公司，信用代码 91330106MA2H8K3Q1A，"
        "法人张三丰，身份证 330106198805121234，手机 13812345678；"
        "2025年营业收入 5,600.00 万元，资产总计 113,900,461,797.94 元。"
    )
    masked = m.mask_text(raw)
    assert "江岚新材料科技有限公司" not in masked and "[APPLICANT_COMPANY]" in masked
    assert "91330106MA2H8K3Q1A" not in masked and "[CREDIT_CODE_1]" in masked
    assert "330106198805121234" not in masked and "[ID_1]" in masked
    assert "13812345678" not in masked and "[PHONE_1]" in masked
    assert "张三丰" not in masked and "[PARTY_1]" in masked
    # 财务金额完整保留
    assert "5,600.00" in masked and "113,900,461,797.94" in masked
    assert m.redaction_counts == {"credit_code": 1, "id_no": 1, "phone": 1, "company_name": 1, "party": 1}
    # 回填仅恢复企业占位符，绝不还原证件/信用代码/手机号
    restored = m.unmask_answer("[APPLICANT_COMPANY] 的代码 [CREDIT_CODE_1] 手机 [PHONE_1] 证件 [ID_1]")
    assert "江岚新材料科技有限公司" in restored
    assert "[CREDIT_CODE_1]" in restored and "91330106MA2H8K3Q1A" not in restored
    assert "[PHONE_1]" in restored and "13812345678" not in restored
    assert "[ID_1]" in restored and "330106198805121234" not in restored


def test_openai_compat_client_masks_outbound_http_payload_and_hides_key():
    captured: list[dict] = []
    client = _mock_client([_reply_text('{"ok": true}')], captured=captured)
    masker = OutboundMasker(company_name="江岚新材料科技有限公司", mask_company=True)
    res = client.chat(
        [{"role": "user", "content": "江岚新材料科技有限公司 代码 91330106MA2H8K3Q1A 手机 13812345678 营收 5,600.00"}],
        json_mode=True,
        masker=masker,
    )
    assert res.total_tokens == 160 and res.model == "deepseek-chat"
    assert len(captured) == 1
    assert captured[0]["url"] == "https://api.deepseek.com/v1/chat/completions"
    assert captured[0]["auth"] == "Bearer sk-test-secret-key-999"
    body = captured[0]["raw_body"]
    assert "91330106MA2H8K3Q1A" not in body and "13812345678" not in body and "江岚新材料科技有限公司" not in body
    assert "[CREDIT_CODE_1]" in body and "[PHONE_1]" in body and "[APPLICANT_COMPANY]" in body
    assert "5,600.00" in body

    # HTTP 错误不泄露 API Key
    err_client = _mock_client([503])
    with pytest.raises(LLMError) as ei:
        err_client.chat([{"role": "user", "content": "hi"}])
    assert "sk-test-secret-key-999" not in str(ei.value) and "503" in str(ei.value)


# ------------------------------------------------------------------ 2. 确定性工具层
@pytest.fixture
def keydata_index():
    chunk = Chunk(
        "m1-p2-c0", 1, "2024年年度报告.pdf", "financial_statement", 2,
        "主要会计数据\n"
        "单位：人民币千元\n"
        "2024年 2023年 本年比上年增减\n"
        "归属于上市公司股东的扣除非经常性损益的净利润 9,145,506 7,133,730 28.20%",
        year=2024,
    )
    return HybridIndex([chunk])


def test_search_evidence_expands_financial_shorthand(keydata_index, monkeypatch):
    queries = []
    search = keydata_index.search

    def capture_search(query, *, k, mode):
        queries.append(query)
        return search(query, k=k, mode=mode)

    monkeypatch.setattr(keydata_index, "search", capture_search)
    query = "扣非归母净利润"
    result = ToolExecutor(keydata_index, {}).search_evidence(query, k=1)

    assert result["query"] == query
    assert queries == [
        "扣非归母净利润 扣除非经常性损益的净利润 归属于上市公司股东的净利润 归属于母公司所有者的净利润"
    ]
    assert "归属于上市公司股东的扣除非经常性损益的净利润" in result["chunks"][0]["text"]


def test_statement_field_keydata_fallback_verifies_original_unit(keydata_index):
    executor = ToolExecutor(keydata_index, statements={})
    result = executor.get_statement_field("扣非归母净利润", 2024)

    assert result["ok"] and result["source"] == "keydata"
    assert result["year"] == 2024 and result["field"] == "扣非归母净利润"
    assert "9,145,506 千元" in result["formatted"]
    citation, = result["citations"]
    assert citation["chunk_id"] == "m1-p2-keydata-扣非归母净利润"
    assert citation["snippet"] == result["formatted"][:160]
    assert not executor.observed_chunks
    tool_citation, = executor.tool_citations
    assert tool_citation.chunk_id == citation["chunk_id"]
    assert executor.tool_outputs == [{"tool": "get_statement_field", "result": result}]

    verified = verify_llm_answer(
        "2024年扣非归母净利润是多少？", result["formatted"].split("（取自", 1)[0],
        [{"chunk_id": citation["chunk_id"], "quote": citation["snippet"]}],
        executor.observed_chunks, executor.tool_outputs,
        tool_citations=executor.tool_citations, years_allowed={2024},
    )
    assert verified.ok, verified


@pytest.mark.parametrize(
    ("source_unit", "answer_amount", "expected_code"),
    [
        pytest.param("千元", "9,145,506 千元", "ok", id="original-thousand-yuan"),
        pytest.param("元", "9,145,506 元", "ok", id="original-yuan"),
        pytest.param("千元", "9,145,507 千元", "llm_number_mismatch", id="fabricated-number"),
        pytest.param("千元", "9,145,506 万元", "llm_unit_mismatch", id="wrong-unit"),
    ],
)
def test_statement_field_keydata_fallback_cites_split_page(source_unit, answer_amount, expected_code):
    page_texts = (
        "江苏恒瑞医药股份有限公司 2024 年年度报告\n7 / 249",
        f"主要会计数据\n单位：人民币{source_unit}\n2024年 2023年 本年比上年增减\n"
        "营业收入 27,984,599 22,819,580 22.63%",
        "主要会计数据\n归属于上市公司股东的扣除非经常性损益的净利润",
        "主要会计数据\n9,145,506 7,133,730 28.20%",
    )
    index = HybridIndex([
        Chunk(f"m1-p7-c{i}", 1, "2024年年度报告.pdf", "financial_statement", 7, text, year=2024)
        for i, text in enumerate(page_texts)
    ])
    executor = ToolExecutor(index, statements={})
    result = executor.get_statement_field("扣非归母净利润", 2024)

    assert result["ok"] and result["source"] == "keydata"
    citation, = result["citations"]
    assert citation["chunk_id"] == "m1-p7-keydata-扣非归母净利润"
    assert f"净利润：9,145,506 {source_unit}" in citation["snippet"]
    assert not executor.observed_chunks
    tool_citation, = executor.tool_citations
    assert tool_citation.chunk_id == citation["chunk_id"]

    verified = verify_llm_answer(
        "2024年扣非归母净利润是多少？", f"2024 年扣非归母净利润为 {answer_amount}。",
        [{"chunk_id": citation["chunk_id"], "quote": citation["snippet"]}],
        executor.observed_chunks, executor.tool_outputs,
        tool_citations=executor.tool_citations, years_allowed={2024},
    )
    assert verified.code == expected_code, verified
    assert verified.ok == (expected_code == "ok")


def test_statement_field_keydata_takes_precedence_over_statement_net_profit(keydata_index):
    fields = ("净利润", "归属于母公司所有者的净利润")
    statements = {
        2024: {
            "cur": {
                field: SimpleNamespace(value=Decimal("633699.46"), raw="6,336,994,647.53", page=147, line=field)
                for field in fields
            },
            "prev": {
                field: SimpleNamespace(value=Decimal("430200.00"), raw="4,302,000,000.00", page=147, line=field)
                for field in fields
            },
            "unit": "元",
            "material_id": 1,
            "filename": "2024年年度报告.pdf",
        }
    }
    executor = ToolExecutor(keydata_index, statements)
    field_name = "扣非归母净利润"

    assert executor._resolve_name(field_name) is None

    result = executor.get_statement_field(field_name, 2024)
    assert result["ok"] is True
    assert result["source"] == "keydata"
    assert "9,145,506 千元" in result["formatted"]
    assert executor.calc_yoy_or_diff("yoy", field_name, year=2024)["ok"] is False


def test_tool_executor_deterministic_decimal_math_and_rules(svc):
    from src.rules.engine import load_rules_config, run_rules
    app = svc.create_from_sample("B_jianglan", "user:officer_li")
    aid = app["id"]
    idx, st = svc._index(aid)
    ex = ToolExecutor(
        idx, st,
        rule_check=lambda: run_rules(app, svc._parsed_docs(aid), load_rules_config()),
        company=app["company_name"],
        mode="hybrid",
    )
    f = ex.execute("get_statement_field", {"field_name": "营业收入", "year": 2025})
    assert f["ok"] and f["value_wan_fmt"] == "5,600.00" and f["citation"]["page"] >= 1

    r = ex.execute("run_accounting_rule", {"topic": "资产负债表是否平衡", "year": 2025})
    assert r["ok"] and "FIN-001" in r["answer"] and "不符" in r["answer"]
    fin001 = next(x for x in r["rules"] if x["rule_id"] == "FIN-001")
    assert fin001["calc"]["rhs"] == "8920.00" and fin001["calc"]["diff"] == "-120.00"
    # 模型直接引用工具 calc 里的 rhs=8,920.00 应通过后置数字保真核验
    vr_rule = verify_llm_answer("2025年资产负债表平不平",
                                "2025年资产负债表不平：资产总计 8,800.00 万元，负债加权益为 8,920.00 万元，差额 -120.00 万元。",
                                [], ex.observed_chunks, ex.tool_outputs, tool_citations=ex.tool_citations,
                                years_allowed={2025})
    assert vr_rule.ok, vr_rule

    yoy = ex.execute("calc_yoy_or_diff", {"operation": "yoy", "field_a": "营业收入", "year": 2025})
    assert yoy["ok"] and yoy["direction"] == "减少" and yoy["pct_change"] == "-42.86%"

    diff = ex.execute("calc_yoy_or_diff", {"operation": "diff", "field_a": "资产总计", "field_b": "负债合计", "year": 2025})
    assert diff["ok"] and diff["value_a_wan"] == "8,800.00"

    srch = ex.execute("search_evidence", {"query": "重大诉讼", "k": 4})
    assert srch["ok"] and srch["count"] >= 1 and ex.observed_chunks


# ------------------------------------------------------------------ 3. 后置硬核验器
def test_verifier_blocks_hallucinations_and_allows_grounded_answers():
    ch = Chunk("m1-p4-c0", 1, "2025审计报告.pdf", "financial_statement", 4,
               "重大诉讼：2025年本公司涉及合同纠纷案件，涉案金额 180.00 万元，尚未终审。", year=2025)
    ch_k = Chunk("m2-p2-c0", 2, "顺丰年报.pdf", "financial_statement", 2,
                 "单位：人民币千元\n归属于上市公司股东的扣除非经常性损益的净利润 9,145,506", year=2024)
    obs = {ch.chunk_id: ch, ch_k.chunk_id: ch_k}

    # 合法原文引用通过
    ok = verify_llm_answer("有哪些重大诉讼", "2025年涉及合同纠纷案件，涉案金额 180.00 万元。",
                           [{"chunk_id": "m1-p4-c0", "quote": "涉及合同纠纷案件，涉案金额 180.00 万元"}],
                           obs, [], years_allowed={2025})
    assert ok.ok and ok.code == "ok"

    # 伪造 chunk_id → 拦截
    bad_id = verify_llm_answer("有哪些重大诉讼", "涉案金额 180.00 万元。",
                               [{"chunk_id": "m999-p1-c0", "quote": "涉案金额 180.00 万元"}], obs, [])
    assert not bad_id.ok and bad_id.code == "llm_invalid_chunk"

    # 编造原文引用 → 拦截
    bad_q = verify_llm_answer("有哪些重大诉讼", "涉案金额 180.00 万元。",
                              [{"chunk_id": "m1-p4-c0", "quote": "公司已被法院强制执行冻结全部账户"}], obs, [])
    assert not bad_q.ok and bad_q.code == "llm_unverified_quote"

    # 篡改/编造数字 → 拦截
    bad_n = verify_llm_answer("有哪些重大诉讼", "涉案金额 280.00 万元。",
                              [{"chunk_id": "m1-p4-c0", "quote": "涉案金额 180.00 万元"}], obs, [])
    assert not bad_n.ok and bad_n.code == "llm_number_mismatch"

    # 千元误标万元 → 拦截
    bad_u = verify_llm_answer("顺丰扣非净利润多少", "2024年扣非归母净利润为 9,145,506 万元。",
                              [{"chunk_id": "m2-p2-c0", "quote": "扣除非经常性损益的净利润 9,145,506"}],
                              obs, [], years_allowed={2024})
    assert not bad_u.ok and bad_u.code == "llm_unit_mismatch"

    # 合规越界（授信建议）→ 拦截
    bad_p = verify_llm_answer("涉案金额多少", "涉案金额 180.00 万元，建议批贷该笔申请。",
                              [{"chunk_id": "m1-p4-c0", "quote": "涉案金额 180.00 万元"}], obs, [])
    assert not bad_p.ok and bad_p.code == "llm_policy_blocked"


# ------------------------------------------------------------------ 4. 端到端受控编排 + 审计 + 降级
@pytest.mark.parametrize("repair_succeeds", [True, False])
def test_controlled_llm_json_repair_after_two_tool_rounds(keydata_index, repair_succeeds):
    captured = []
    question = "2024年扣非归母净利润是多少？"
    final_answer = "2024 年扣非归母净利润为 9,145,506 千元。"
    valid_json = json.dumps({
        "answerable": True,
        "answer": final_answer,
        "refusal_reason": "",
        "citations": [],
    }, ensure_ascii=False)
    client = _mock_client([
        _reply_tool("call_1", "search_evidence", {"query": question, "k": 1}),
        _reply_tool("call_2", "get_statement_field", {"field_name": "扣非归母净利润", "year": 2024}),
        _reply_text("{malformed"),
        _reply_text(valid_json if repair_succeeds else "still malformed"),
    ], captured=captured)

    answer, audit = answer_controlled(question, keydata_index, {}, {2024}, llm_client=client)

    assert audit["rounds"] == len(captured) == 4
    assert [bool(req["json"].get("tools")) for req in captured] == [True, True, False, False]
    assert all(req["json"]["response_format"] == {"type": "json_object"} for req in captured[2:])
    assert answer.refused == (not repair_succeeds)
    if repair_succeeds:
        assert answer.route == "llm_tool" and answer.answer == final_answer
        assert audit["verified"] is True
    else:
        assert answer.route == audit["verify_code"] == "llm_bad_json"
        assert audit["verified"] is False


def test_pre_gates_short_circuit_zero_llm_calls(tmp_path):
    captured: list[dict] = []
    client = _mock_client([], captured=captured)
    svc = PrecheckService(Database(tmp_path / "t.db"), tmp_path / "up", as_of=AS_OF, llm_client=client)
    aid = svc.create_from_sample("B_jianglan", "user:officer_li")["id"]

    for q, expect_route in [
        ("这笔贷款能不能批", "policy_gate"),
        ("贵州茅台2025年营业收入是多少", "company_gate"),
        ("2019年营业收入是多少", "year_gate"),
    ]:
        ans = svc.ask(aid, q, "user:officer_li", strategy="llm_controlled")
        assert ans["refused"] and ans["route"] == expect_route, (q, ans)

    assert len(captured) == 0   # 前置门控全部短路，0 次模型调用
    assert not [r for r in svc.audit_log(aid) if r["action"] == "llm_call"]


def test_controlled_llm_tool_call_flow_and_audit(tmp_path):
    captured: list[dict] = []
    replies = [
        _reply_tool("call_1", "get_statement_field", {"field_name": "营业收入", "year": 2025}),
        _reply_text(json.dumps({
            "answerable": True,
            "answer": "[APPLICANT_COMPANY] 2025 年营业收入为 5,600.00 万元。",
            "refusal_reason": "",
            "citations": [],
        }, ensure_ascii=False)),
    ]
    client = _mock_client(replies, captured=captured)
    svc = PrecheckService(Database(tmp_path / "t.db"), tmp_path / "up", as_of=AS_OF, llm_client=client)
    aid = svc.create_from_sample("B_jianglan", "user:officer_li")["id"]

    ans = svc.ask(aid, "2025年营业收入是多少", "user:officer_li", strategy="llm_controlled")
    assert not ans["refused"] and ans["route"] == "llm_tool"
    assert "5,600.00" in ans["answer"] and "江岚新材料科技有限公司" in ans["answer"]
    assert ans["citations"] and ans["diagnostics"]["verification"]["ok"] is True
    assert ans["diagnostics"]["llm_masked"] is True

    # 验证外发 HTTP 报文已脱敏，不含客户全称与统一社会信用代码
    assert len(captured) == 2
    for req in captured:
        assert "江岚新材料科技有限公司" not in req["raw_body"]
        assert "91330106" not in req["raw_body"]

    # 验证 llm_call 审计落库且不含明文敏感信息
    llm_logs = [r for r in svc.audit_log(aid) if r["action"] == "llm_call"]
    assert len(llm_logs) == 1
    detail = llm_logs[0]["detail"]
    assert detail["masked"] is True and detail["verified"] is True
    assert detail["model"] == "deepseek-chat" and "get_statement_field" in detail["tool_calls"]
    assert detail["total_tokens"] == 285
    assert "江岚新材料科技有限公司" not in json.dumps(detail, ensure_ascii=False)


def test_controlled_llm_fail_closed_on_hallucination(tmp_path):
    captured: list[dict] = []
    svc = PrecheckService(Database(tmp_path / "t.db"), tmp_path / "up", as_of=AS_OF)
    aid = svc.create_from_sample("B_jianglan", "user:officer_li")["id"]
    idx, _ = svc._index(aid)
    # 先拿一个真实存在的切片 ID，但让模型编造一个不存在的数字
    real_cid = idx.chunks[0].chunk_id
    real_quote = idx.chunks[0].text.splitlines()[-1][:20]
    svc._llm_client = _mock_client([
        _reply_text(json.dumps({
            "answerable": True,
            "answer": "2025年涉案赔偿金为 9,876,543.21 万元。",
            "refusal_reason": "",
            "citations": [{"chunk_id": real_cid, "quote": real_quote}],
        }, ensure_ascii=False))
    ], captured=captured)

    ans = svc.ask(aid, "有哪些重大诉讼", "user:officer_li", strategy="llm_controlled")
    assert ans["refused"] and ans["route"] == "llm_number_mismatch"
    assert ans["diagnostics"]["verification"]["ok"] is False
    llm_logs = [r for r in svc.audit_log(aid) if r["action"] == "llm_call"]
    assert len(llm_logs) == 1 and llm_logs[0]["detail"]["verified"] is False
    assert llm_logs[0]["detail"]["verify_code"] == "llm_number_mismatch"


def test_controlled_llm_fallback_and_deterministic_override(tmp_path):
    captured: list[dict] = []
    svc = PrecheckService(
        Database(tmp_path / "t.db"), tmp_path / "up", as_of=AS_OF,
        llm_client=_mock_client([502], captured=captured),
    )
    aid = svc.create_from_sample("B_jianglan", "user:officer_li")["id"]

    # 显式指定 deterministic 时不触发任何 LLM 调用
    d_ans = svc.ask(aid, "2025年营业收入是多少", "user:officer_li", strategy="deterministic")
    assert not d_ans["refused"] and "5,600.00" in d_ans["answer"]
    assert len(captured) == 0

    # LLM 返回 502 时自动降级回确定性基线，不崩溃
    fb = svc.ask(aid, "2025年营业收入是多少", "user:officer_li", strategy="llm_controlled")
    assert not fb["refused"] and "5,600.00" in fb["answer"]
    assert fb["diagnostics"]["strategy"] == "deterministic_fallback"
    assert "502" in fb["diagnostics"]["fallback_from_llm"]
    llm_logs = [r for r in svc.audit_log(aid) if r["action"] == "llm_call"]
    assert len(llm_logs) == 1 and llm_logs[0]["detail"]["fallback"] is True


# ------------------------------------------------------------------ 5. API 层（需要 TestClient）
def test_api_ask_strategy_and_meta_hides_api_key(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from src.api.main import create_app

    monkeypatch.setenv("LLM_MODE", "openai_compat")
    monkeypatch.setenv("LLM_API_KEY", "sk-super-secret-do-not-leak")
    monkeypatch.setenv("LLM_MODEL", "deepseek-chat")

    captured: list[dict] = []
    mock = _mock_client([
        _reply_tool("c1", "get_statement_field", {"field_name": "营业收入", "year": 2025}),
        _reply_text(json.dumps({
            "answerable": True,
            "answer": "2025 年营业收入为 5,600.00 万元。",
            "refusal_reason": "",
            "citations": [],
        }, ensure_ascii=False)),
    ], captured=captured)
    svc = PrecheckService(Database(tmp_path / "t.db"), tmp_path / "up", as_of=AS_OF, llm_client=mock)
    client = TestClient(create_app(svc))

    meta_resp = client.get("/api/meta")
    assert meta_resp.status_code == 200
    assert "sk-super-secret-do-not-leak" not in meta_resp.text
    assert meta_resp.json()["llm"]["configured"] is True
    assert meta_resp.json()["llm"]["model"] == "deepseek-chat"

    h = login_headers(client, "user:officer_li", "officer123")
    aid = client.post("/api/applications/from-sample", json={"sample": "B_jianglan"}, headers=h).json()["id"]
    r_det = client.post(f"/api/applications/{aid}/ask", json={"question": "2025年营业收入是多少", "strategy": "deterministic"}, headers=h)
    assert r_det.status_code == 200 and len(captured) == 0

    r_llm = client.post(f"/api/applications/{aid}/ask", json={"question": "2025年营业收入是多少", "strategy": "llm_controlled"}, headers=h)
    assert r_llm.status_code == 200
    body = r_llm.json()
    assert not body["refused"] and body["route"] == "llm_tool" and "5,600.00" in body["answer"]
    assert "sk-super-secret-do-not-leak" not in r_llm.text
    audit = client.get(f"/api/applications/{aid}/audit", headers=h).json()
    assert any(x["action"] == "llm_call" and x["detail"]["verified"] is True for x in audit)
