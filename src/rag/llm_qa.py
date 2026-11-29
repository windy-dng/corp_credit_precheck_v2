"""Layer 3 — 脱敏受控 LLM 问答编排器（Tool-Calling + 严格 JSON + 后置硬校验 + 异常降级）。

流程：
1. 先走 Layer 1 确定性前置门控（越权/他司/空材料/年份）→ 命中即拒答，0 LLM Token 消耗。
2. 通过 OutboundMasker 脱敏出站上下文（信用代码/身份证/手机号/私营申请人全称占位替换）。
3. 允许 LLM 最多调用 2 轮确定性金融工具（get_statement_field / run_accounting_rule / calc_yoy_or_diff / search_evidence），
   严禁 LLM 自己做财务计算。
4. 最终 JSON 经 Layer 4 确定性后置核验器（verify_llm_answer）逐项核对引用、原文子串、数字、单位与合规边界；
   核验不通过 → 强制拦截拒答（Fail-Closed，宁拒不错）。
5. 若外部 API 超时/报错且开启 fallback_deterministic，自动降级至离线确定性基线并在 diagnostics 标明。
"""
from __future__ import annotations

import json
import re
from dataclasses import asdict

from src import config
from src.llm.client import LLMError, OpenAICompatClient
from src.llm.gateway import OutboundMasker
from src.rag import deterministic
from src.rag.gates import check_pre_gates
from src.rag.retriever import HybridIndex
from src.rag.tools import TOOL_SCHEMAS, ToolExecutor
from src.rag.types import Answer, Citation
from src.rag.verifier import verify_llm_answer

SYSTEM_PROMPT = """你是对公信贷材料预审平台的受控问答助手。你只能基于当前单笔申请的材料和确定性工具返回结果作答。

必须严格遵守以下铁律：
1. 【严禁心算、编造数字或自行换算单位】凡涉及财务报表科目金额、会计勾稽平衡、同比变动或两科目差额，必须优先调用工具（get_statement_field / run_accounting_rule / calc_yoy_or_diff），并直接使用工具返回的原数字（含 calc 中的 lhs/rhs/diff）和原单位。严禁自己折算单位或附带约数（例如原文是「9,145,506 千元」，必须原样写「9,145,506 千元」，严禁自行换算成「约 91.46 亿元」或「万元」附在括号里）。
2. 【严守原文与证据】回答非报表事实（诉讼、担保、审计师、前五大客户、借款用途、主要会计数据摘要表等）时，依据已给证据切片或调用 search_evidence；每条引用必须给出真实的 chunk_id 与原文逐字片段 quote（切勿自行改写或拼凑数字）。
3. 【宁拒不错】若材料未披露该信息、年份不匹配、或存在近义词/主体串扰（如问供应商但原文仅披露客户、问扣非净利润但原文只有净利润），必须拒答（answerable=false），绝不拿相近数字顶替。
4. 【严守合规边界】绝不给出授信审批结论（批不批、批多少额度）或投资建议。
5. 【严格输出 JSON】最终回复必须是且仅是一个合法 JSON 对象，不要附加 markdown 说明文字：
{"answerable": true或false, "answer": "简洁准确、带明确单位的回答（拒答时留空）", "refusal_reason": "拒答理由（可答时留空）", "citations": [{"chunk_id": "引用的切片ID", "quote": "原文逐字片段"}]}
"""


def _parse_json_payload(raw: str) -> dict | None:
    text = (raw or "").strip()
    if not text:
        return None
    m = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.S | re.I)
    if m:
        text = m.group(1).strip()
    try:
        obj = json.loads(text)
        return obj if isinstance(obj, dict) else None
    except ValueError:
        pass
    start, end = text.find("{"), text.rfind("}")
    if start >= 0 and end > start:
        try:
            obj = json.loads(text[start:end + 1])
            return obj if isinstance(obj, dict) else None
        except ValueError:
            return None
    return None


def _merge_counts(dst: dict[str, int], src: dict[str, int]) -> None:
    for k, v in (src or {}).items():
        dst[k] = dst.get(k, 0) + int(v or 0)


def answer_controlled(
    question: str,
    index: HybridIndex,
    statements: dict,
    years_available: set[int],
    *,
    llm_client: OpenAICompatClient,
    k: int = 5,
    mode: str = "hybrid",
    company: str = "",
    rule_check=None,
    company_short: str = "",
    company_ticker: str = "",
    company_aliases=(),
    mask_company: bool | None = None,
    fallback_deterministic: bool = True,
    enable_tools: bool = True,
    enable_verifier: bool = True,
) -> tuple[Answer, dict]:
    """返回 (Answer, llm_audit_meta)。若前置门控直接拒答，llm_audit_meta 为空字典（未触发模型调用）。"""
    q = (question or "").strip()
    header_years = deterministic._keydata_header_years(index)
    pre_refusal, req_years, covered_years = check_pre_gates(
        q, index, years_available, header_years,
        company=company, company_short=company_short,
        company_ticker=company_ticker, company_aliases=company_aliases,
    )
    if pre_refusal is not None:
        return pre_refusal, {}

    # 私营对公贷款申请人默认脱敏公司名；公开上市公司年报（带证券代码）保留公开简称便于核对，同时仍脱敏全部信用代码/证件号/手机号
    eff_mask_company = (not bool(company_ticker)) if mask_company is None else bool(mask_company)
    masker = OutboundMasker(company_name=company, mask_company=eff_mask_company)
    executor = ToolExecutor(index, statements, rule_check=rule_check, company=company, mode=mode)

    # 预召回 top-k 原文切片，减少简单事实问答的轮次与延迟
    initial_hits = executor.search_evidence(q, k=k)["chunks"]
    avail_years = sorted(statements.keys())
    avail_fields = sorted({f for st in statements.values() for f in st.get("cur", {})})[:40]
    ctx_lines = [
        f"问题：{q}",
        f"本申请覆盖年份：{sorted(covered_years)}；已解析财务报表年度：{avail_years}",
    ]
    if avail_fields:
        ctx_lines.append(f"已解析结构化报表科目示例（可用 get_statement_field 精确查数）：{', '.join(avail_fields)}")
    ctx_lines.append("已预检索的相关原文切片（可直接引用 chunk_id，或调用工具补充查询）：")
    for ch in initial_hits:
        ctx_lines.append(f"--- [{ch['chunk_id']}] {ch['filename']} 第{ch['page']}页 (year={ch['year']}) ---\n{ch['text']}")

    messages: list[dict] = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": "\n".join(ctx_lines)},
    ]

    total_prompt = total_completion = total_tokens = total_latency = 0
    redactions: dict[str, int] = {}
    requested_model = llm_client.model
    served_model = llm_client.model
    rounds = 0
    parsed_json: dict | None = None
    last_content = ""

    try:
        # 最多 2 轮工具调用 + 1 轮最终作答（关闭工具消融时仅 1 轮严格 JSON）
        max_steps = 3 if enable_tools else 2
        for step in range(max_steps):
            rounds += 1
            allow_tools = TOOL_SCHEMAS if (enable_tools and step < 2) else None
            res = llm_client.chat(
                messages,
                tools=allow_tools,
                json_mode=(allow_tools is None),
                masker=masker,
                temperature=0.0,
            )
            served_model = res.served_model or res.model or served_model
            total_prompt += res.prompt_tokens
            total_completion += res.completion_tokens
            total_tokens += res.total_tokens
            total_latency += res.latency_ms
            _merge_counts(redactions, res.redaction_counts)
            last_content = res.content

            if res.tool_calls and allow_tools is not None:
                messages.append({
                    "role": "assistant",
                    "content": res.content or "",
                    "tool_calls": [
                        {"id": tc["id"], "type": "function",
                         "function": {"name": tc["name"], "arguments": tc["raw_arguments"]}}
                        for tc in res.tool_calls
                    ],
                })
                for tc in res.tool_calls:
                    tool_res = executor.execute(tc["name"], tc["arguments"])
                    messages.append({
                        "role": "tool",
                        "tool_call_id": tc["id"],
                        "content": json.dumps(tool_res, ensure_ascii=False),
                    })
                continue

            parsed_json = _parse_json_payload(res.content)
            if parsed_json is not None:
                break
            # 格式偏离时做一次轻量 JSON 修复提示
            messages.append({"role": "assistant", "content": res.content})
            messages.append({"role": "user", "content": "请严格仅输出符合约定 schema 的单个 JSON 对象，不要包含额外文字。"})
    except LLMError as e:
        audit_meta = {
            "purpose": "qa",
            "model": served_model,
            "requested_model": requested_model,
            "served_model": served_model,
            "prompt_version": llm_client.prompt_version,
            "masked": True,
            "redaction_counts": redactions,
            "tool_calls": executor.tools_called,
            "rounds": rounds,
            "verified": False,
            "verify_code": "llm_error",
            "error": str(e),
            "fallback": bool(fallback_deterministic),
            "latency_ms": total_latency,
            "prompt_tokens": total_prompt,
            "completion_tokens": total_completion,
            "total_tokens": total_tokens,
        }
        if fallback_deterministic:
            fb = deterministic.answer(
                q, index, statements, years_available, k=config.RAG_TOP_K, mode=mode,
                company=company, rule_check=rule_check, company_short=company_short,
                company_ticker=company_ticker, company_aliases=company_aliases,
            )
            fb.diagnostics = {**fb.diagnostics, "strategy": "deterministic_fallback",
                              "fallback_from_llm": str(e), "llm_masked": True}
            return fb, audit_meta
        return Answer(q, True, "", "llm_error", f"受控大模型调用失败：{e}",
                      diagnostics={"strategy": "llm_controlled", "error": str(e)}), audit_meta

    non_search_tools = [t for t in executor.tools_called if t != "search_evidence"]
    base_audit = {
        "purpose": "qa",
        "model": served_model,
        "requested_model": requested_model,
        "served_model": served_model,
        "prompt_version": llm_client.prompt_version,
        "masked": True,
        "redaction_counts": redactions,
        "tool_calls": executor.tools_called,
        "rounds": rounds,
        "latency_ms": total_latency,
        "prompt_tokens": total_prompt,
        "completion_tokens": total_completion,
        "total_tokens": total_tokens,
    }

    if parsed_json is None:
        audit_meta = {**base_audit, "verified": False, "verify_code": "llm_bad_json", "verify_reason": "无法解析结构化 JSON"}
        return Answer(
            q, True, "", "llm_unverified", "模型输出格式未通过结构化校验，已拦截拒答",
            diagnostics={"strategy": "llm_controlled", "model": served_model, "requested_model": requested_model,
                         "raw_preview": last_content[:120],
                         "llm_masked": True, "redaction_counts": redactions},
        ), audit_meta

    answerable = bool(parsed_json.get("answerable"))
    raw_ans = masker.unmask_answer(str(parsed_json.get("answer") or "").strip())
    raw_reason = masker.unmask_answer(str(parsed_json.get("refusal_reason") or "").strip())
    raw_cits = parsed_json.get("citations") if isinstance(parsed_json.get("citations"), list) else []
    norm_cits = []
    for item in raw_cits:
        if isinstance(item, dict) and item.get("chunk_id"):
            norm_cits.append({
                "chunk_id": str(item.get("chunk_id") or "").strip(),
                "quote": masker.unmask_answer(str(item.get("quote") or "").strip()),
            })

    if not answerable:
        audit_meta = {**base_audit, "verified": True, "verify_code": "llm_refusal"}
        return Answer(
            q, True, "", "llm_refusal", raw_reason or "材料中未找到足够证据，拒绝作答",
            diagnostics={"strategy": "llm_controlled", "model": served_model, "requested_model": requested_model,
                         "used_tools": executor.tools_called,
                         "llm_masked": True, "redaction_counts": redactions,
                         "verification": {"ok": True, "code": "llm_refusal"}},
        ), audit_meta

    # Layer 4 确定性后置硬核验（Fail-Closed；enable_verifier=False 仅用于轨道 A 消融对照）
    vr = verify_llm_answer(
        q, raw_ans, norm_cits, executor.observed_chunks, executor.tool_outputs,
        tool_citations=executor.tool_citations, years_allowed=covered_years,
    )
    if enable_verifier and not vr.ok:
        audit_meta = {**base_audit, "verified": False, "verify_code": vr.code, "verify_reason": vr.reason}
        return Answer(
            q, True, "", vr.code, f"模型输出未通过原文核验，已拦截拒答（{vr.reason}）",
            diagnostics={"strategy": "llm_controlled", "model": served_model, "requested_model": requested_model,
                         "used_tools": executor.tools_called,
                         "llm_masked": True, "redaction_counts": redactions, "verification": asdict(vr)},
        ), audit_meta

    # 组装已验证引用列表（优先原文切片引用，其次确定性工具引用）
    cits: list[Citation] = []
    seen_ids: set[str] = set()
    for item in norm_cits:
        cid = item["chunk_id"]
        if cid in seen_ids:
            continue
        if cid in executor.observed_chunks:
            ch = executor.observed_chunks[cid]
            cits.append(Citation(ch.chunk_id, ch.material_id, ch.filename, ch.page,
                                 (item["quote"] or ch.text)[:160], 0.0, 0.0))
            seen_ids.add(cid)
    for tc in executor.tool_citations:
        if tc.chunk_id not in seen_ids:
            cits.append(tc)
            seen_ids.add(tc.chunk_id)

    route = "llm_tool" if non_search_tools else "llm_extractive"
    audit_meta = {**base_audit, "verified": vr.ok, "verify_code": vr.code, "verifier_enforced": bool(enable_verifier)}
    return Answer(
        q, False, raw_ans, route, "",
        citations=cits,
        diagnostics={
            "strategy": "llm_controlled",
            "model": served_model,
            "requested_model": requested_model,
            "served_model": served_model,
            "prompt_version": llm_client.prompt_version,
            "used_tools": executor.tools_called,
            "llm_masked": True,
            "redaction_counts": redactions,
            "verification": asdict(vr),
        },
    ), audit_meta
