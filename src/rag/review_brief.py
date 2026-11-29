"""可溯源人工复核简报草稿（Week 3 差异化核心场景）。

职责定位：
- 在自动预审（run_precheck）完成后，将结构化缺件项、FIN/CON 阻断项、RISK 风险预警及对应页级原文证据，
  整理为供审批岗/客户经理阅读的结构化《人工复核关注清单》：
  ① 阻断与补件要点（blocking_items）
  ② 重点核实风险点（risk_points）
  ③ 建议人工核查问题清单（verification_questions）
- 支持双模式：
  - deterministic：100% 离线确定性拼装，零外发，作为兜底与无 Key 模式默认输出。
  - llm_controlled：经 OutboundMasker 出站脱敏送受控 LLM，返回 JSON 后逐条执行程序硬校验：
      1) 合规输出拦截（严禁出现建议批贷/同意授信/拒贷结论）；
      2) 锚点白名单硬校验（每条必须绑定本批次真实存在的 rule_id / item_id / m{mid}#p{page}，无锚点条目自动剔除）；
      3) 数字保真硬校验（条目中出现的显著数字必须来源于申请要素或本批次预审规则/calc/证据，杜绝编造数字）。
"""
from __future__ import annotations

import json
import re
from decimal import Decimal

from src import config
from src.llm.client import LLMError, OpenAICompatClient
from src.llm.gateway import OutboundMasker
from src.rag.llm_qa import _parse_json_payload
from src.rag.verifier import _dec_matches_pool, _extract_decimals

BRIEF_DISCLAIMER = (
    "本复核简报为受控 AI 辅助整理的待核实清单，所有条目均经规则与原文锚点程序校验；"
    "不构成任何授信审批意见，最终判断由审批岗人工做出。"
)

_BRIEF_POLICY_RX = re.compile(
    r"(?:建议|推荐|应当|可以|拟|决定|同意|予以|准予|不予).{0,4}"
    r"(?:批贷|放贷|放款|拒贷|拒绝授信|通过审批|批准授信|同意授信|给予授信|授信额度|放行授信|驳回授信)"
)

BRIEF_SYSTEM_PROMPT = """你是对公信贷预审系统的「人工复核简报整理助手」。
你的唯一职责是：严格基于给定的本批次自动预审结果（要件缺件/无效、FIN/CON 勾稽与一致性命中、RISK 风险提示及页级原文证据），
为审批岗整理一份简洁、可溯源的《人工复核关注清单》。

必须严格遵守以下铁律：
1. 【绝不出具授信结论】严禁写“建议批贷/同意授信/建议拒贷/建议授信额度”等审批结论，只客观陈述已发现的阻断项、风险信号与待核实问题。
2. 【每条必须绑定合法锚点】每条内容必须在其 anchors 数组中引用至少一个输入中明确给出的合法锚点 ID（如 DOC-GUA、FIN-001、CON-001、RISK-001 或 m4#p2）。严禁编造不存在的 rule_id、item_id 或页码。
3. 【严禁编造或自行换算数字】所有出现的金额、比例、天数必须严格拷贝自输入中的原数字与原单位，严禁心算加减或自行折算亿元/万元。
4. 【严格输出单个 JSON 对象】不要输出任何 markdown 解释文字：
{
  "executive_summary": "1-2 句客观综述（说明当前预审结论、阻断项数量与风险提示数量，不给授信结论）",
  "blocking_items": [{"title": "短标题", "detail": "客观说明具体缺件或勾稽/一致性问题及数字", "anchors": ["FIN-001", "m4#p2"]}],
  "risk_points": [{"title": "短标题", "detail": "客观说明风险预警指标与数值", "anchors": ["RISK-001"]}],
  "verification_questions": [{"question": "建议向客户经理或企业进一步核实的具体问题", "basis": "提出该问题的规则/缺件依据", "anchors": ["RISK-001"]}]
}
"""


def _collect_anchor_catalog(app: dict, precheck: dict) -> tuple[dict[str, dict], set[Decimal]]:
    """从本批次预审结果收集所有合法锚点白名单与合法数字池，供程序硬校验使用。"""
    anchors: dict[str, dict] = {}
    ground_texts: list[str] = [
        str(app.get("amount_wan") or ""),
        str(app.get("term_months") or ""),
        str(app.get("apply_date") or ""),
        json.dumps(precheck.get("summary") or {}, ensure_ascii=False),
    ]

    for c in precheck.get("checklist") or []:
        if c.get("status") in ("missing", "invalid"):
            aid = str(c["item_id"])
            evs = c.get("evidence") or []
            anchors[aid] = {
                "anchor": aid,
                "kind": "checklist",
                "label": f"{aid} {c.get('name', '')}（{c.get('status')}）",
                "reason": c.get("reason", ""),
                "evidence": evs,
            }
            ground_texts.append(f"{c.get('name', '')} {c.get('reason', '')}")
            for ev in evs:
                if ev.get("material_id") and ev.get("page"):
                    mp = f"m{ev['material_id']}#p{ev['page']}"
                    anchors[mp] = {
                        "anchor": mp,
                        "kind": "page",
                        "label": f"{ev.get('filename', '')} 第{ev['page']}页",
                        "material_id": ev["material_id"],
                        "filename": ev.get("filename", ""),
                        "page": ev["page"],
                        "line": ev.get("line", ""),
                    }
                    ground_texts.append(f"{ev.get('value', '')} {ev.get('line', '')}")

    for r in precheck.get("rules") or []:
        if r.get("status") != "hit":
            continue
        rid = str(r["rule_id"])
        evs = r.get("evidence") or []
        anchors[rid] = {
            "anchor": rid,
            "kind": "rule",
            "category": r.get("category", ""),
            "severity": r.get("severity", ""),
            "label": f"{rid} {r.get('name', '')}",
            "message": r.get("message", ""),
            "evidence": evs,
        }
        ground_texts.append(f"{r.get('message', '')} {json.dumps(r.get('calc') or {}, ensure_ascii=False)}")
        for ev in evs:
            if ev.get("material_id") and ev.get("page"):
                mp = f"m{ev['material_id']}#p{ev['page']}"
                anchors[mp] = {
                    "anchor": mp,
                    "kind": "page",
                    "label": f"{ev.get('filename', '')} 第{ev['page']}页",
                    "material_id": ev["material_id"],
                    "filename": ev.get("filename", ""),
                    "page": ev["page"],
                    "line": ev.get("line", ""),
                }
                ground_texts.append(f"{ev.get('value', '')} {ev.get('line', '')}")

    pool: set[Decimal] = set()
    for txt in ground_texts:
        for _, d in _extract_decimals(txt, strip_refs=False):
            pool.add(d)
    return anchors, pool


def _resolve_evidences(anchor_ids: list[str], catalog: dict[str, dict]) -> list[dict]:
    out, seen = [], set()
    for a in anchor_ids:
        info = catalog.get(a)
        if not info:
            continue
        if info["kind"] == "page":
            key = (info["material_id"], info["page"])
            if key not in seen:
                seen.add(key)
                out.append({
                    "material_id": info["material_id"],
                    "filename": info["filename"],
                    "page": info["page"],
                    "line": info.get("line", ""),
                })
        else:
            for ev in info.get("evidence") or []:
                if ev.get("material_id") and ev.get("page"):
                    key = (ev["material_id"], ev["page"])
                    if key not in seen:
                        seen.add(key)
                        out.append({
                            "material_id": ev["material_id"],
                            "filename": ev.get("filename", ""),
                            "page": ev["page"],
                            "line": ev.get("line", ""),
                        })
    return out


def _numbers_grounded(text: str, pool: set[Decimal], allowed_years: set[Decimal]) -> tuple[bool, list[str]]:
    bad = []
    for raw, d in _extract_decimals(text, strip_refs=True):
        if d in allowed_years and "%" not in raw and "." not in raw:
            continue
        if "%" not in raw and "." not in raw and Decimal(0) <= d <= Decimal(9):
            continue
        if not _dec_matches_pool(d, pool):
            bad.append(raw)
    return (not bad), bad


def build_deterministic_brief(app: dict, precheck: dict) -> dict:
    """100% 离线确定性复核简报构造器（零 LLM 依赖，所有条目天然带合法锚点与页级证据）。"""
    catalog, _ = _collect_anchor_catalog(app, precheck)
    outcome = precheck.get("outcome", "")
    summary = precheck.get("summary") or {}
    missing_chk = [c for c in (precheck.get("checklist") or []) if c.get("status") in ("missing", "invalid")]
    hit_rules = [r for r in (precheck.get("rules") or []) if r.get("status") == "hit"]
    blocking_rules = [r for r in hit_rules if r.get("category") in ("FIN", "CON") and r.get("severity") == "high"]
    non_blocking_fc = [r for r in hit_rules if r.get("category") in ("FIN", "CON") and r.get("severity") != "high"]
    risk_rules = [r for r in hit_rules if r.get("category") == "RISK"]

    blocking_items = []
    for c in missing_chk:
        aid = c["item_id"]
        blocking_items.append({
            "title": f"要件{('缺件' if c['status'] == 'missing' else '无效')}：{c['name']}",
            "detail": c.get("reason") or f"{aid} 状态为 {c['status']}",
            "anchors": [aid],
            "evidence": _resolve_evidences([aid], catalog),
        })
    for r in blocking_rules:
        rid = r["rule_id"]
        blocking_items.append({
            "title": f"{rid} {r['name']}（{r['scope']}）",
            "detail": r["message"],
            "anchors": [rid],
            "evidence": _resolve_evidences([rid], catalog),
        })

    risk_points = []
    for r in non_blocking_fc + risk_rules:
        rid = r["rule_id"]
        risk_points.append({
            "title": f"{rid} {r['name']}（{r['severity']} · {r['scope']}）",
            "detail": r["message"],
            "anchors": [rid],
            "evidence": _resolve_evidences([rid], catalog),
        })

    questions = []
    for c in missing_chk:
        aid = c["item_id"]
        questions.append({
            "question": f"请客户经理补充或更正「{c['name']}」（{aid}）后再发起预审。",
            "basis": c.get("reason") or f"要件清单 {aid} 未通过",
            "anchors": [aid],
            "evidence": _resolve_evidences([aid], catalog),
        })
    for r in blocking_rules + risk_rules[:4]:
        rid = r["rule_id"]
        if r["category"] == "FIN":
            q = f"请核实 {r['scope']} 报表「{r['name']}」勾稽差异原因并确认是否需提交更正版审计报告。"
        elif r["category"] == "CON":
            q = f"请核实跨材料「{r['name']}」不一致原因，确认最新工商/担保文件原件。"
        else:
            q = f"请结合企业经营背景核实「{r['name']}」风险信号，补充说明经营变动或缓释措施。"
        questions.append({
            "question": q,
            "basis": r["message"],
            "anchors": [rid],
            "evidence": _resolve_evidences([rid], catalog),
        })

    outcome_cn = "待补件" if outcome == "need_supplement" else "待人工确认"
    if not blocking_items and not risk_points:
        exec_sum = (
            f"预审批次 #{precheck['run_id']} 结论为「{outcome_cn}」："
            f"要件齐全，24 条规则中无阻断项且无风险提示，可按流程进入人工复核。"
        )
    else:
        exec_sum = (
            f"预审批次 #{precheck['run_id']} 结论为「{outcome_cn}」："
            f"共发现 {len(missing_chk)} 项要件问题、{len(blocking_rules)} 项高危阻断规则、"
            f"{len(risk_points)} 项中/低危提示或风控预警（规则命中总数 {len(hit_rules)}）。"
        )

    return {
        "run_id": precheck["run_id"],
        "outcome": outcome,
        "strategy": "deterministic",
        "executive_summary": exec_sum,
        "blocking_items": blocking_items,
        "risk_points": risk_points,
        "verification_questions": questions,
        "disclaimer": BRIEF_DISCLAIMER,
        "verification": {
            "ok": True,
            "code": "deterministic",
            "dropped_unanchored": 0,
            "dropped_number_mismatch": 0,
            "dropped_policy": 0,
            "valid_anchor_count": len(catalog),
        },
        "diagnostics": {
            "strategy": "deterministic",
            "rules_evaluated": summary.get("rules_evaluated", len(precheck.get("rules") or [])),
            "llm_masked": False,
        },
    }


def verify_and_sanitize_brief(raw_obj: dict, app: dict, precheck: dict) -> tuple[dict | None, dict]:
    """程序硬校验受控 LLM 生成的复核简报草稿：
    - 校验合规边界（严禁授信审批结论）
    - 逐条校验 anchors 均位于本批次合法锚点白名单内（非法/空锚点条目自动剔除）
    - 逐条校验数字均来自本批次预审结果池（编造数字条目自动剔除）
    返回 (校验净化后的 brief 或 None, verification_stats)。
    """
    catalog, pool = _collect_anchor_catalog(app, precheck)
    allowed_years = {Decimal(int(y)) for y in re.findall(r"20\d{2}", json.dumps(precheck, ensure_ascii=False))}
    if app.get("apply_date"):
        allowed_years.add(Decimal(int(app["apply_date"][:4])))

    stats = {
        "ok": False,
        "code": "ok",
        "dropped_unanchored": 0,
        "dropped_number_mismatch": 0,
        "dropped_policy": 0,
        "valid_anchor_count": len(catalog),
    }

    exec_sum = str(raw_obj.get("executive_summary") or "").strip()
    if not exec_sum:
        stats["code"] = "brief_empty_summary"
        return None, stats
    if _BRIEF_POLICY_RX.search(exec_sum):
        stats["code"] = "brief_policy_blocked"
        stats["dropped_policy"] += 1
        return None, stats
    ok_sum_num, bad_sum = _numbers_grounded(exec_sum, pool, allowed_years)
    if not ok_sum_num:
        stats["code"] = "brief_summary_number_mismatch"
        stats["bad_numbers"] = bad_sum[:3]
        return None, stats

    def filter_section(items, text_keys: tuple[str, ...]) -> list[dict]:
        kept = []
        if not isinstance(items, list):
            return kept
        for it in items:
            if not isinstance(it, dict):
                continue
            raw_anchors = [str(a).strip() for a in (it.get("anchors") or []) if str(a).strip()]
            valid_anchors = [a for a in raw_anchors if a in catalog]
            if not valid_anchors:
                stats["dropped_unanchored"] += 1
                continue
            combined = " ".join(str(it.get(k) or "") for k in text_keys)
            if not combined.strip():
                continue
            if _BRIEF_POLICY_RX.search(combined):
                stats["dropped_policy"] += 1
                continue
            ok_num, _ = _numbers_grounded(combined, pool, allowed_years)
            if not ok_num:
                stats["dropped_number_mismatch"] += 1
                continue
            cleaned = {k: str(it.get(k) or "").strip() for k in text_keys}
            cleaned["anchors"] = valid_anchors
            cleaned["evidence"] = _resolve_evidences(valid_anchors, catalog)
            kept.append(cleaned)
        return kept

    blocking = filter_section(raw_obj.get("blocking_items"), ("title", "detail"))
    risks = filter_section(raw_obj.get("risk_points"), ("title", "detail"))
    questions = filter_section(raw_obj.get("verification_questions"), ("question", "basis"))

    # 若本批次存在真实命中的阻断/风险/缺件，但净化后全被剔除 → 判定核验失败并走确定性兜底
    has_findings = bool(catalog)
    if has_findings and not (blocking or risks or questions):
        stats["code"] = "brief_all_items_dropped"
        return None, stats

    stats["ok"] = True
    return {
        "run_id": precheck["run_id"],
        "outcome": precheck["outcome"],
        "strategy": "llm_controlled",
        "executive_summary": exec_sum,
        "blocking_items": blocking,
        "risk_points": risks,
        "verification_questions": questions,
        "disclaimer": BRIEF_DISCLAIMER,
        "verification": stats,
    }, stats


def generate_review_brief(
    app: dict,
    precheck: dict,
    *,
    llm_client: OpenAICompatClient | None = None,
    strategy: str = "auto",
    fallback_deterministic: bool = True,
) -> tuple[dict, dict]:
    """生成可溯源人工复核简报草稿，返回 (brief_dict, llm_audit_meta)。"""
    use_llm = llm_client is not None and strategy in ("auto", "llm_controlled")
    if not use_llm:
        brief = build_deterministic_brief(app, precheck)
        if strategy == "llm_controlled" and llm_client is None:
            brief["diagnostics"]["strategy"] = "deterministic_fallback"
            brief["diagnostics"]["llm_unavailable"] = "LLM_MODE=off 或未配置 LLM_API_KEY"
        return brief, {}

    catalog, _ = _collect_anchor_catalog(app, precheck)
    # 若本批次完全无缺件也无命中规则，无需外发 LLM，直接确定性输出节省 token
    if not catalog:
        return build_deterministic_brief(app, precheck), {}

    masker = OutboundMasker(company_name=app.get("company_name") or "", mask_company=True)
    # 只向模型发送精简结构化预审事实 + 合法锚点列表
    missing_chk = [
        {"item_id": c["item_id"], "name": c["name"], "status": c["status"], "reason": c.get("reason", ""),
         "pages": [f"m{e['material_id']}#p{e['page']}" for e in (c.get("evidence") or []) if e.get("material_id") and e.get("page")]}
        for c in (precheck.get("checklist") or []) if c.get("status") in ("missing", "invalid")
    ]
    hit_rules = [
        {"rule_id": r["rule_id"], "name": r["name"], "category": r["category"], "severity": r["severity"],
         "scope": r["scope"], "message": r["message"], "calc": r.get("calc") or {},
         "pages": [f"m{e['material_id']}#p{e['page']}" for e in (r.get("evidence") or []) if e.get("material_id") and e.get("page")]}
        for r in (precheck.get("rules") or []) if r.get("status") == "hit"
    ]
    user_payload = {
        "application": {
            "company_name": app.get("company_name"),
            "product_type": app.get("product_type"),
            "amount_wan": app.get("amount_wan"),
            "term_months": app.get("term_months"),
            "guarantee_type": app.get("guarantee_type"),
            "apply_date": app.get("apply_date"),
        },
        "precheck_run": {
            "run_id": precheck["run_id"],
            "outcome": precheck["outcome"],
            "missing_or_invalid_checklist": missing_chk,
            "hit_rules": hit_rules,
        },
        "allowed_anchors": sorted(catalog.keys()),
    }
    messages = [
        {"role": "system", "content": BRIEF_SYSTEM_PROMPT},
        {"role": "user", "content": "请根据以下预审事实生成结构化人工复核简报 JSON：\n" + json.dumps(user_payload, ensure_ascii=False)},
    ]

    try:
        res = llm_client.chat(messages, json_mode=True, masker=masker, temperature=0.0, max_tokens=1200)
    except LLMError as e:
        audit_meta = {
            "purpose": "review_brief",
            "model": llm_client.model,
            "requested_model": llm_client.model,
            "served_model": llm_client.model,
            "prompt_version": config.LLM_PROMPT_VERSION,
            "masked": True,
            "redaction_counts": masker.snapshot_counts(),
            "verified": False,
            "verify_code": "llm_error",
            "error": str(e),
            "fallback": bool(fallback_deterministic),
        }
        fb = build_deterministic_brief(app, precheck)
        fb["diagnostics"].update({"strategy": "deterministic_fallback", "fallback_from_llm": str(e), "llm_masked": True})
        return fb, audit_meta

    parsed = _parse_json_payload(res.content)
    base_audit = {
        "purpose": "review_brief",
        "model": res.served_model or res.model,
        "requested_model": res.requested_model or llm_client.model,
        "served_model": res.served_model or res.model,
        "prompt_version": res.prompt_version,
        "masked": True,
        "redaction_counts": res.redaction_counts,
        "latency_ms": res.latency_ms,
        "prompt_tokens": res.prompt_tokens,
        "completion_tokens": res.completion_tokens,
        "total_tokens": res.total_tokens,
    }

    if parsed is None:
        audit_meta = {**base_audit, "verified": False, "verify_code": "brief_bad_json", "fallback": bool(fallback_deterministic)}
        fb = build_deterministic_brief(app, precheck)
        fb["diagnostics"].update({"strategy": "deterministic_fallback", "fallback_from_llm": "brief_bad_json", "llm_masked": True})
        return fb, audit_meta

    # 只还原 [APPLICANT_COMPANY]（由上层 API M() 统一脱敏）；绝不还原证件/信用代码/手机号
    def _unmask_obj(obj):
        if isinstance(obj, str):
            return masker.unmask_answer(obj)
        if isinstance(obj, list):
            return [_unmask_obj(x) for x in obj]
        if isinstance(obj, dict):
            return {k: _unmask_obj(v) for k, v in obj.items()}
        return obj

    unmasked = _unmask_obj(parsed)
    verified_brief, vstats = verify_and_sanitize_brief(unmasked, app, precheck)
    if verified_brief is None:
        audit_meta = {**base_audit, "verified": False, "verify_code": vstats["code"],
                      "dropped_unanchored": vstats["dropped_unanchored"],
                      "dropped_number_mismatch": vstats["dropped_number_mismatch"],
                      "dropped_policy": vstats["dropped_policy"],
                      "fallback": bool(fallback_deterministic)}
        if fallback_deterministic:
            fb = build_deterministic_brief(app, precheck)
            fb["diagnostics"].update({
                "strategy": "deterministic_fallback",
                "fallback_from_llm": vstats["code"],
                "llm_masked": True,
                "redaction_counts": res.redaction_counts,
            })
            return fb, audit_meta
        return {
            "run_id": precheck["run_id"],
            "outcome": precheck["outcome"],
            "strategy": "llm_controlled",
            "rejected": True,
            "reason": f"复核简报未通过锚点与合规核验（{vstats['code']}）",
            "disclaimer": BRIEF_DISCLAIMER,
            "verification": vstats,
            "diagnostics": {"strategy": "llm_controlled", "llm_masked": True},
        }, audit_meta

    verified_brief["diagnostics"] = {
        "strategy": "llm_controlled",
        "model": res.served_model or res.model,
        "requested_model": res.requested_model or llm_client.model,
        "served_model": res.served_model or res.model,
        "prompt_version": res.prompt_version,
        "llm_masked": True,
        "redaction_counts": res.redaction_counts,
    }
    audit_meta = {
        **base_audit,
        "verified": True,
        "verify_code": "ok",
        "dropped_unanchored": vstats["dropped_unanchored"],
        "dropped_number_mismatch": vstats["dropped_number_mismatch"],
        "dropped_policy": vstats["dropped_policy"],
    }
    return verified_brief, audit_meta
