"""Layer 2 — 确定性金融工具层（LLM 严禁自己算数，所有取数/勾稽/同比差额均由本层 Decimal 执行）。

提供标准 OpenAI Function Calling 工具定义（TOOL_SCHEMAS）与绑定单笔申请上下文的 ToolExecutor。
"""
from __future__ import annotations

import re
from dataclasses import replace
from decimal import Decimal, ROUND_HALF_UP

from src.rag.retriever import Chunk, HybridIndex, tokenize
from src.rag.types import Citation
from src.rules.engine import q2

TOOL_SCHEMAS: list[dict] = [
    {
        "type": "function",
        "function": {
            "name": "get_statement_field",
            "description": "从已解析的结构化财务报表（Decimal）中精确查询某科目金额（返回万元值、原表值与原表单位及页码出处）。也支持扣非归母净利润等主要会计数据摘要表指标。查报表科目数值时必须优先调用，不要自己估算或换算。",
            "parameters": {
                "type": "object",
                "properties": {
                    "field_name": {"type": "string", "description": "财务报表科目名或简称，如：营业收入、归属于母公司股东的净利润、货币资金、资产总计、基本每股收益"},
                    "year": {"type": "integer", "description": "查询年度，如 2024；不填则取最新报表年度"},
                },
                "required": ["field_name"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_accounting_rule",
            "description": "调用 24 条确定性 Decimal 会计勾稽规则引擎复算报表平衡与恒等式（如资产=负债+权益、净利润=利润总额-所得税、现金流量表期初+净增加=期末），返回勾稽结论、算式、各科目数值及页码证据。",
            "parameters": {
                "type": "object",
                "properties": {
                    "topic": {"type": "string", "description": "勾稽核对主题，如：资产负债表是否平衡、利润总额扣所得税是否等于净利润、现金流量表期初加净增加是否等于期末"},
                    "year": {"type": "integer", "description": "目标年度，可选"},
                },
                "required": ["topic"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "calc_yoy_or_diff",
            "description": "使用 Decimal 精确计算单科目同比变动（operation=yoy）或两科目之差（operation=diff），严禁模型口算加减乘除。",
            "parameters": {
                "type": "object",
                "properties": {
                    "operation": {"type": "string", "enum": ["yoy", "diff"], "description": "yoy=本期对比上期的变动额与变动幅度(%)；diff=field_a 减去 field_b"},
                    "field_a": {"type": "string", "description": "主科目名（如营业收入、资产总计）"},
                    "field_b": {"type": "string", "description": "仅 operation=diff 时必填，被减科目名（如负债合计）"},
                    "year": {"type": "integer", "description": "目标年度，可选"},
                },
                "required": ["operation", "field_a"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_evidence",
            "description": "在当前申请材料内做 BM25 + 向量 + RRF 混合检索，返回带 chunk_id 与页码的原文切片，用于回答非报表事实（诉讼、担保、审计师、前五大客户、借款用途、主要会计数据摘要表等）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "检索关键词（建议使用年报规范词，如：重大诉讼、会计师事务所、对外担保、扣除非经常性损益）"},
                    "k": {"type": "integer", "description": "返回切片数量，默认 6，上限 10"},
                },
                "required": ["query"],
            },
        },
    },
]


class ToolExecutor:
    """绑定单笔申请的确定性工具执行器；同时记录所有已观察切片与工具结果，供后置核验器逐项核对。"""

    def __init__(
        self,
        index: HybridIndex,
        statements: dict,
        rule_check=None,
        company: str = "",
        mode: str = "hybrid",
    ):
        self.index = index
        self.statements = statements or {}
        self.rule_check = rule_check
        self.company = company or ""
        self.mode = mode
        self.observed_chunks: dict[str, Chunk] = {}
        self.tool_outputs: list[dict] = []
        self.tool_citations: list[Citation] = []
        self.tools_called: list[str] = []

    def _all_fields(self) -> set[str]:
        from src.rag.deterministic import STATEMENT_FIELDS
        fields = set(STATEMENT_FIELDS)
        for st in self.statements.values():
            fields |= set(st.get("cur", {}))
            fields |= set(st.get("prev", {}))
        return fields

    def _resolve_name(self, raw_name: str) -> str | None:
        if re.search(r"扣除非经常|扣非", raw_name or ""):
            return None

        from src.rag.deterministic import FIELD_SYNONYMS, NORMALIZE, _resolve_field, match_field
        text = (raw_name or "").strip()
        for a, b in NORMALIZE:
            text = text.replace(a, b)
        text = re.sub(r"现金流(?!量)", "现金流量", text)
        all_fields = self._all_fields()
        fld, _ = match_field(text, all_fields)
        if fld is None:
            fld = next((v for s_, v in FIELD_SYNONYMS.items() if s_ in text), None)
        return _resolve_field(fld, all_fields) or fld

    def _lookup_field(self, fld: str, year: int | None):
        if not self.statements:
            return None, None, None, None
        target_y = year if year is not None else max(self.statements)
        st, col = self.statements.get(target_y), "cur"
        fv = st["cur"].get(fld) if st else None
        if fv is None and self.statements.get(target_y + 1):
            st, col = self.statements[target_y + 1], "prev"
            fv = st.get("prev", {}).get(fld)
        return target_y, st, col, fv

    def _record_citation(self, cit: Citation) -> dict:
        if not any(c.chunk_id == cit.chunk_id and c.page == cit.page for c in self.tool_citations):
            self.tool_citations.append(cit)
        return {
            "chunk_id": cit.chunk_id,
            "material_id": cit.material_id,
            "filename": cit.filename,
            "page": cit.page,
            "snippet": cit.snippet,
        }

    def get_statement_field(self, field_name: str, year: int | None = None) -> dict:
        if re.search(r"扣除非经常|扣非", field_name or ""):
            return self._statement_field_fallback(
                field_name, year, f"未在主要会计数据表中找到「{field_name}」"
            )

        from src.rag.deterministic import _field_core, _fmt_wan, _is_per_share_field
        if not self.statements:
            return self._statement_field_fallback(
                field_name, year, "本申请尚未解析出结构化财务报表字段，请改用 search_evidence 检索原文"
            )
        fld = self._resolve_name(field_name)
        if not fld:
            return self._statement_field_fallback(
                field_name, year, f"未在报表中匹配到科目「{field_name}」，可改用 search_evidence 检索摘要表或附注"
            )
        y, st, col, fv = self._lookup_field(fld, year)
        if fv is None or st is None:
            return self._statement_field_fallback(field_name, year, f"{y} 年报表未包含科目「{fld}」")
        unit = st.get("unit", "万元")
        src = "" if col == "cur" else f"（取自 {y + 1} 年报表上期比较数）"
        if _is_per_share_field(fld):
            rawv = getattr(fv, "raw", "") or str(fv.value)
            formatted = f"{y} 年{_field_core(fld) or fld}为 {rawv} 元/股{src}"
            unit_out = "元/股"
        else:
            raw = f"，原表 {fv.raw} {unit}" if getattr(fv, "raw", "") and unit != "万元" else ""
            formatted = f"{y} 年{fld}为 {_fmt_wan(fv.value)} 万元{src}{raw}"
            unit_out = unit
        cit = Citation(f"m{st['material_id']}-p{fv.page}-field-{fld}", st["material_id"], st["filename"], fv.page, fv.line, 0.0, 0.0)
        out = {
            "ok": True,
            "year": y,
            "field": fld,
            "value_wan": str(q2(fv.value)),
            "value_wan_fmt": _fmt_wan(fv.value),
            "raw": getattr(fv, "raw", "") or str(q2(fv.value)),
            "unit": unit_out,
            "comparative": col == "prev",
            "formatted": formatted,
            "citation": self._record_citation(cit),
        }
        self.tool_outputs.append({"tool": "get_statement_field", "result": out})
        return out

    def _statement_field_fallback(self, field_name: str, year: int | None, error: str) -> dict:
        from src.rag.deterministic import _keydata_answer

        if not re.search(r"扣除非经常|扣非", field_name or ""):
            return {"ok": False, "error": error}
        target_y = int(year) if year is not None else None
        years = {target_y} if target_y is not None else set()
        ans = _keydata_answer(field_name, field_name, self.index, self.statements, years)
        if ans is None:
            return {"ok": False, "error": error}
        if ans.refused:
            return {"ok": False, "error": ans.reason}

        cits = []
        for c in ans.citations:
            tool_cit = replace(
                c,
                chunk_id=f"m{c.material_id}-p{c.page}-keydata-{field_name}",
                snippet=(ans.answer or c.snippet)[:160],
            )
            cits.append(self._record_citation(tool_cit))
        out = {
            "ok": True,
            "source": "keydata",
            "year": target_y,
            "field": field_name,
            "formatted": ans.answer,
            "citations": cits,
        }
        self.tool_outputs.append({"tool": "get_statement_field", "result": out})
        return out

    def run_accounting_rule(self, topic: str, year: int | None = None) -> dict:
        from src.rag.deterministic import RULE_GROUPS, RULE_KEYS, _rule_answer, _strip_stmt_names
        if self.rule_check is None or not self.statements:
            return {"ok": False, "error": "本申请缺少结构化报表或规则引擎回调，无法执行勾稽核对"}
        years = {int(year)} if year is not None else set()
        all_rules = self.rule_check()
        ans = _rule_answer(topic, lambda: all_rules, self.statements, years)
        if ans is None:
            return {"ok": False, "error": f"未能按「{topic}」定位到具体会计勾稽规则，请明确涉及科目（资产/负债/权益/净利润/现金流）"}
        # 同步透传匹配规则的结构化 calc（含 lhs / rhs / diff / checks），避免模型自行加总并让后置核验器有据可查
        q_norm = _strip_stmt_names(topic)
        group = next((g for g in RULE_GROUPS if re.search(g[0], q_norm)), None)
        ids = list(group[1]) if group else []
        named = [rid for rid, keys in RULE_KEYS if all(k in q_norm for k in keys)]
        if named and all(r in ids for r in named):
            ids = list(dict.fromkeys(named))
        matched = [
            {
                "rule_id": r.rule_id,
                "name": r.name,
                "scope": r.scope,
                "status": r.status,
                "message": r.message,
                "calc": r.calc,
            }
            for r in all_rules
            if r.rule_id in ids and r.status in ("hit", "pass") and (not years or r.scope in {str(y) for y in years})
        ]
        cits = [self._record_citation(c) for c in ans.citations]
        out = {"ok": True, "route": ans.route, "answer": ans.answer, "rules": matched, "citations": cits}
        self.tool_outputs.append({"tool": "run_accounting_rule", "result": out})
        return out

    def calc_yoy_or_diff(self, operation: str, field_a: str, field_b: str | None = None, year: int | None = None) -> dict:
        from src.rag.deterministic import _fmt_wan
        if not self.statements:
            return {"ok": False, "error": "无结构化报表字段，无法执行 Decimal 计算"}
        fa = self._resolve_name(field_a)
        if not fa:
            return {"ok": False, "error": f"未匹配到科目「{field_a}」"}
        target_y = int(year) if year is not None else max(self.statements)

        if operation == "yoy":
            st = self.statements.get(target_y)
            if not st or fa not in st.get("cur", {}):
                return {"ok": False, "error": f"{target_y} 年报表缺少科目「{fa}」"}
            cur_fv = st["cur"][fa]
            prev_fv = st.get("prev", {}).get(fa)
            if prev_fv is None and self.statements.get(target_y - 1):
                prev_fv = self.statements[target_y - 1].get("cur", {}).get(fa)
            if prev_fv is None:
                return {"ok": False, "error": f"缺少 {target_y - 1} 年「{fa}」比较数，无法计算同比"}
            diff = q2(cur_fv.value - prev_fv.value)
            abs_diff = q2(abs(diff))
            pct_str = None
            if prev_fv.value != 0:
                pct = ((cur_fv.value - prev_fv.value) / abs(prev_fv.value) * Decimal(100)).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )
                pct_str = f"{pct:+.2f}%"
            cit = Citation(f"m{st['material_id']}-p{cur_fv.page}-yoy-{fa}", st["material_id"], st["filename"], cur_fv.page, cur_fv.line, 0.0, 0.0)
            direction = "增加" if diff >= 0 else "减少"
            out = {
                "ok": True,
                "operation": "yoy",
                "year": target_y,
                "field": fa,
                "cur_wan": _fmt_wan(cur_fv.value),
                "prev_wan": _fmt_wan(prev_fv.value),
                "diff_wan": _fmt_wan(diff),
                "abs_diff_wan": _fmt_wan(abs_diff),
                "direction": direction,
                "pct_change": pct_str,
                "formatted": (f"{target_y} 年{fa}为 {_fmt_wan(cur_fv.value)} 万元，上年为 {_fmt_wan(prev_fv.value)} 万元，"
                              f"同比{direction} {_fmt_wan(abs_diff)} 万元" + (f"（{pct_str}）" if pct_str else "")),
                "citation": self._record_citation(cit),
            }
            self.tool_outputs.append({"tool": "calc_yoy_or_diff", "result": out})
            return out

        if operation == "diff":
            if not field_b:
                return {"ok": False, "error": "operation=diff 时必须提供 field_b"}
            fb = self._resolve_name(field_b)
            if not fb:
                return {"ok": False, "error": f"未匹配到科目「{field_b}」"}
            ya, sta, _, fva = self._lookup_field(fa, target_y)
            yb, stb, _, fvb = self._lookup_field(fb, target_y)
            if fva is None or fvb is None or sta is None or stb is None:
                return {"ok": False, "error": f"{target_y} 年缺少「{fa}」或「{fb}」，无法做差"}
            diff = q2(fva.value - fvb.value)
            abs_diff = q2(abs(diff))
            c1 = Citation(f"m{sta['material_id']}-p{fva.page}-diff-{fa}", sta["material_id"], sta["filename"], fva.page, fva.line, 0.0, 0.0)
            c2 = Citation(f"m{stb['material_id']}-p{fvb.page}-diff-{fb}", stb["material_id"], stb["filename"], fvb.page, fvb.line, 0.0, 0.0)
            out = {
                "ok": True,
                "operation": "diff",
                "year": ya,
                "field_a": fa,
                "field_b": fb,
                "value_a_wan": _fmt_wan(fva.value),
                "value_b_wan": _fmt_wan(fvb.value),
                "diff_wan": _fmt_wan(diff),
                "abs_diff_wan": _fmt_wan(abs_diff),
                "formatted": (f"{ya} 年{fa}（{_fmt_wan(fva.value)} 万元）减去 {fb}（{_fmt_wan(fvb.value)} 万元），"
                              f"差额为 {_fmt_wan(diff)} 万元"),
                "citations": [self._record_citation(c1), self._record_citation(c2)],
            }
            self.tool_outputs.append({"tool": "calc_yoy_or_diff", "result": out})
            return out

        return {"ok": False, "error": f"不支持的 operation：{operation}"}

    def search_evidence(self, query: str, k: int = 6) -> dict:
        k = max(1, min(int(k or 6), 10))
        raw_query = (query or "").strip()
        sq = raw_query
        for t in sorted({t for t in tokenize(sq) if len(t) >= 2 and t in self.company}, key=len, reverse=True):
            sq = sq.replace(t, " ")
        if "扣非" in raw_query:
            sq += " 扣除非经常性损益的净利润"
        if "归母净利润" in raw_query:
            sq += " 归属于上市公司股东的净利润 归属于母公司所有者的净利润"
        if re.search(r"\bEPS\b", raw_query, re.IGNORECASE | re.ASCII):
            sq += " 基本每股收益"
        if re.search(r"\bROE\b", raw_query, re.IGNORECASE | re.ASCII):
            sq += " 加权平均净资产收益率"
        if "经营现金流" in raw_query:
            sq += " 经营活动产生的现金流量净额"
        hits = self.index.search(sq if sq.strip() else query, k=k, mode=self.mode)
        items = []
        for idx_i, _, bm25_s, vec_s in hits:
            c = self.index.chunks[idx_i]
            self.observed_chunks[c.chunk_id] = c
            items.append({
                "chunk_id": c.chunk_id,
                "material_id": c.material_id,
                "filename": c.filename,
                "page": c.page,
                "year": c.year,
                "bm25": round(bm25_s, 3),
                "vec": round(vec_s, 3),
                "text": c.text,
            })
        return {"ok": True, "query": query, "count": len(items), "chunks": items}

    def execute(self, name: str, arguments: dict) -> dict:
        self.tools_called.append(name)
        args = arguments if isinstance(arguments, dict) else {}
        try:
            if name == "get_statement_field":
                return self.get_statement_field(str(args.get("field_name", "")), args.get("year"))
            if name == "run_accounting_rule":
                return self.run_accounting_rule(str(args.get("topic", "")), args.get("year"))
            if name == "calc_yoy_or_diff":
                return self.calc_yoy_or_diff(str(args.get("operation", "")), str(args.get("field_a", "")),
                                             args.get("field_b"), args.get("year"))
            if name == "search_evidence":
                return self.search_evidence(str(args.get("query", "")), int(args.get("k", 6) or 6))
            return {"ok": False, "error": f"未知工具：{name}"}
        except Exception as e:  # noqa: BLE001 — 工具异常不崩溃主流程
            return {"ok": False, "error": f"工具执行失败：{type(e).__name__}: {e}"}
