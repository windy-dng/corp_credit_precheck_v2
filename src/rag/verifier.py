"""Layer 4 — 确定性后置硬核验器（Fail-Closed）：在 LLM 回答返回给用户前逐项核验。

五道硬校验（任一不通过即拦截拒答，宁拒不错）：
1. 合规输出校验：拦截授信审批结论或证券投资建议。
2. 引用归属校验：所有引用的 chunk_id 必须真实存在于本申请已观察切片或确定性工具结果中。
3. 原文子串校验：引用 quote 经空白/全角归一后须真实落于对应切片原文（子串或 ≥85% 连续块覆盖）。
4. 数字保真校验：答案中的显著数字（金额/百分比/数量）必须在工具返回值或引用原文中找得到对应数值。
5. 单位一致校验：未使用万元换算工具时，若原文明确声明「单位：千元」且未提万元，禁止把数错标为「万元」。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from difflib import SequenceMatcher

from src.rag.retriever import Chunk
from src.rag.types import Citation

_OUTPUT_POLICY_RX = re.compile(
    r"(?:建议|推荐|可以|应当|同意|予以|准予|拟同意|不予).{0,4}"
    r"(?:批贷|放贷|放款|通过审批|批准授信|同意授信|给予授信|授信额度|买入|建仓|抄底|加仓|增持|长期持有)"
)
_NUM_TOKEN_RX = re.compile(r"(?<![A-Za-z0-9])(-?\d[\d,]*(?:\.\d+)?%?)(?![A-Za-z0-9])")
_UNIT_DECL_RX = re.compile(r"单位[：:]\s*(?:人民币)?\s*(百万元|千元|万元|亿元|元)")
_PAGE_OR_REF_RX = re.compile(r"第\s*\d+\s*页|p\d+|\[\d+\]|FIN-\d+|CON-\d+|RISK-\d+|DOC-[A-Z]+")


@dataclass
class VerificationResult:
    ok: bool
    code: str
    reason: str = ""
    checks: dict = field(default_factory=dict)


def _norm_text(s: str) -> str:
    if not s:
        return ""
    trans = str.maketrans("（）：，。；！？－−—％“”‘’", "():,.;!?---%\"\"''")
    s = s.translate(trans)
    return re.sub(r"\s+", "", s).lower()


def _parse_dec(tok: str) -> Decimal | None:
    s = tok.strip().rstrip("%").replace(",", "")
    if not s or s in ("-", "."):
        return None
    try:
        return Decimal(s)
    except InvalidOperation:
        return None


def _extract_decimals(text: str, *, strip_refs: bool = False) -> list[tuple[str, Decimal]]:
    if strip_refs:
        text = _PAGE_OR_REF_RX.sub(" ", text)
    out = []
    for m in _NUM_TOKEN_RX.finditer(text):
        raw = m.group(1)
        d = _parse_dec(raw)
        if d is not None:
            out.append((raw, d))
    return out


def _quote_in_chunk(quote: str, chunk_text: str) -> bool:
    nq, nc = _norm_text(quote), _norm_text(chunk_text)
    if len(nq) < 2 or not nc:
        return False
    if nq in nc:
        return True
    blocks = SequenceMatcher(None, nq, nc, autojunk=False).get_matching_blocks()
    matched = sum(b.size for b in blocks if b.size >= 2)
    return (matched / len(nq)) >= 0.85


def _dec_matches_pool(val: Decimal, pool: set[Decimal]) -> bool:
    if val in pool or -val in pool:
        return True
    # 允许原文/工具小数四舍五入到 2 位小数（如 3699616.885684 → 3699616.89）
    for p in pool:
        if p == 0 and val == 0:
            return True
        if abs(val - p) <= Decimal("0.01") and abs(p) >= Decimal("1"):
            return True
        # 百分比/小数两位四舍五入（例如 0.42857 → 42.86%）
        if abs(val - p * Decimal(100)) <= Decimal("0.02") and Decimal("0") < abs(p) < Decimal("10"):
            return True
    return False


def verify_llm_answer(
    question: str,
    answer_text: str,
    citations: list[dict],
    observed_chunks: dict[str, Chunk],
    tool_outputs: list[dict],
    tool_citations: list[Citation] | None = None,
    years_allowed: set[int] | None = None,
) -> VerificationResult:
    checks: dict[str, bool] = {}
    ans = (answer_text or "").strip()
    if not ans:
        return VerificationResult(False, "llm_empty_answer", "模型未给出有效答案内容", checks)

    # 1. 合规输出拦截
    if _OUTPUT_POLICY_RX.search(ans):
        checks["policy_output"] = False
        return VerificationResult(False, "llm_policy_blocked", "模型输出疑似包含授信结论或投资建议，已拦截", checks)
    checks["policy_output"] = True

    # 2. 引用归属与存在性校验
    tool_cit_ids = {c.chunk_id for c in (tool_citations or [])}
    valid_chunk_objs: list[Chunk] = []
    used_tool_backing = bool(tool_outputs and tool_citations)
    if not citations and not used_tool_backing:
        checks["citation_present"] = False
        return VerificationResult(False, "llm_missing_citation", "模型回答未附带任何有效原文引用或工具依据", checks)
    checks["citation_present"] = True

    for item in citations:
        cid = str(item.get("chunk_id") or "").strip()
        quote = str(item.get("quote") or "").strip()
        if cid in observed_chunks:
            ch = observed_chunks[cid]
            if not _quote_in_chunk(quote, ch.text):
                checks["quote_grounded"] = False
                return VerificationResult(False, "llm_unverified_quote", f"引用片段与原文切片 {cid} 不一致", checks)
            valid_chunk_objs.append(ch)
        elif cid in tool_cit_ids:
            continue
        else:
            checks["chunk_exists"] = False
            return VerificationResult(False, "llm_invalid_chunk", f"引用了不存在或未检索到的切片 ID：{cid}", checks)
    checks["chunk_exists"] = True
    checks["quote_grounded"] = True

    # 3. 数字保真校验
    ground_texts = [ch.text for ch in valid_chunk_objs]
    if tool_outputs:
        ground_texts.append(json.dumps(tool_outputs, ensure_ascii=False))
    # 若只引用了工具 citation 没引用 chunk，也把工具 citation 的 snippet 纳入
    for tc in (tool_citations or []):
        ground_texts.append(tc.snippet)

    pool: set[Decimal] = set()
    for gt in ground_texts:
        for _, d in _extract_decimals(gt, strip_refs=False):
            pool.add(d)

    q_nums = {d for _, d in _extract_decimals(question, strip_refs=False)}
    allowed_years = {Decimal(y) for y in (years_allowed or set())}
    mismatched: list[str] = []
    for raw_tok, d in _extract_decimals(ans, strip_refs=True):
        # 放行问题本身里已有的年份/数字（如「2024 年」「前 5 名」）以及允许覆盖的年份
        if d in q_nums or (d in allowed_years and "%" not in raw_tok and "." not in raw_tok):
            continue
        # 放行纯序号类小整数（1~9 且不带小数/百分号），除非问题是数量题（几家/多少个/人数）
        is_count_q = bool(re.search(r"几[家个名位所人]|多少[家个名位所人]|数量|人数", question))
        if not is_count_q and "%" not in raw_tok and "." not in raw_tok and Decimal(0) <= d <= Decimal(9):
            continue
        if not _dec_matches_pool(d, pool):
            mismatched.append(raw_tok)
    if mismatched:
        checks["numbers_grounded"] = False
        return VerificationResult(False, "llm_number_mismatch",
                                  f"答案中出现无法在原文或确定性工具中找到依据的数字：{mismatched[:3]}", checks)
    checks["numbers_grounded"] = True

    # 4. 单位一致校验（未经过万元换算工具时，原文或 keydata 的千元金额误标为万元 → 拦下）
    used_wan_tool = any(
        t.get("tool") in ("get_statement_field", "run_accounting_rule", "calc_yoy_or_diff")
        and (t.get("result") or {}).get("source") != "keydata"
        for t in tool_outputs
    )
    if not used_wan_tool and "万元" in ans and "千元" not in ans and "折合" not in ans:
        chunk_blob = "\n".join(ch.text for ch in valid_chunk_objs)
        chunk_uses_thousand = "千元" in _UNIT_DECL_RX.findall(chunk_blob) and "万元" not in chunk_blob
        keydata_results = (
            json.dumps(t["result"], ensure_ascii=False)
            for t in tool_outputs
            if (t.get("result") or {}).get("source") == "keydata"
        )
        if chunk_uses_thousand or any("千元" in result and "万元" not in result for result in keydata_results):
            checks["unit_consistent"] = False
            return VerificationResult(False, "llm_unit_mismatch",
                                      "原文声明单位为千元，模型未经换算误标为万元，已拦截", checks)
    checks["unit_consistent"] = True
    return VerificationResult(True, "ok", "", checks)
