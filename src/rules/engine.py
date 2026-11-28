"""可审计规则引擎：Decimal 计算、每条规则返回 rule_id / 严重级别 / 证据字段 / 计算过程。

规则分三类：
- FIN  财务勾稽（会计恒等式、跨期衔接、关键科目完整性）——命中即材料本身有问题，需补正/说明
- CON  一致性（申请单、申请书、执照、担保函、授权书之间）——命中需补正
- RISK 风险预警（同比恶化、杠杆、担保覆盖、额度合理性）——提示人工关注，不单独构成补件
"""
from __future__ import annotations

import json
from dataclasses import dataclass, asdict, field
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from typing import Callable

from src.config import AMOUNT_TOLERANCE, RULES_CONFIG_PATH
from src.materials.dates import add_months, parse_license_end
from src.materials.parser import FieldValue, ParsedDoc

D = Decimal


@dataclass
class Evidence:
    material_id: int | None
    filename: str
    page: int | None
    field: str
    value: str
    line: str = ""


@dataclass
class RuleResult:
    rule_id: str
    name: str
    category: str
    severity: str           # high | medium | low
    status: str             # hit | pass | skipped
    scope: str              # 如 "2025" / "application"
    message: str
    evidence: list[Evidence] = field(default_factory=list)
    calc: dict = field(default_factory=dict)

    def to_dict(self):
        d = asdict(self)
        return d


@dataclass
class Context:
    app: dict
    docs: list[tuple[int, ParsedDoc]]
    thresholds: dict[str, Decimal]

    def of_type(self, t: str) -> list[tuple[int, ParsedDoc]]:
        return [(m, d) for m, d in self.docs if d.doc_type == t]

    def first(self, t: str):
        x = self.of_type(t)
        return x[0] if x else (None, None)

    def statements(self) -> dict[int, tuple[int, ParsedDoc]]:
        return {d.year: (m, d) for m, d in self.of_type("financial_statement") if d.year}

    def latest_statement(self):
        st = self.statements()
        if not st:
            return None, None
        return st[max(st)]


@dataclass
class RuleDef:
    rule_id: str
    name: str
    category: str
    severity: str
    description: str
    fn: Callable[["RuleDef", Context], list[RuleResult]]


REGISTRY: list[RuleDef] = []


def rule(rule_id, name, category, severity, description):
    def deco(fn):
        REGISTRY.append(RuleDef(rule_id, name, category, severity, description, fn))
        return fn
    return deco


def q2(x: Decimal) -> Decimal:
    return x.quantize(D("0.01"), rounding=ROUND_HALF_UP)


def pct(x: Decimal) -> str:
    return f"{(x * 100).quantize(D('0.1'), rounding=ROUND_HALF_UP)}%"


def ev(mid, doc: ParsedDoc, name: str, fv: FieldValue | None) -> Evidence:
    if fv is None:
        return Evidence(mid, doc.filename if doc else "", None, name, "缺失")
    return Evidence(mid, doc.filename, fv.page, name, str(fv.value), fv.line)


def mk(r: RuleDef, status, scope, msg, evidence=None, calc=None, severity=None) -> RuleResult:
    return RuleResult(r.rule_id, r.name, r.category, severity or r.severity, status, scope, msg, evidence or [], calc or {})


# ---------------------------------------------------------------- FIN：报表勾稽
def tolerance(doc: ParsedDoc, n_terms: int) -> Decimal:
    """勾稽容差：默认 0.01 万元；原表按千元等取整时，每项最多有半个记账单位的舍入误差，按项数放宽。"""
    p = getattr(doc, "precision_wan", None)
    if p is None:
        return AMOUNT_TOLERANCE
    return max(AMOUNT_TOLERANCE, q2(D(p) * n_terms / 2))


def _identity(r: RuleDef, ctx: Context, lhs: str, terms: list[tuple[int, str]]) -> list[RuleResult]:
    out = []
    for year, (mid, doc) in sorted(ctx.statements().items()):
        cur = doc.statement.get("cur", {})
        need = [lhs] + [t for _, t in terms]
        miss = [n for n in need if n not in cur]
        if miss:
            out.append(mk(r, "skipped", str(year), f"缺少科目 {miss}，无法校验"))
            continue
        rhs = sum((D(s) * cur[t].value for s, t in terms), D(0))
        diff = q2(cur[lhs].value - rhs)
        expr = f"{lhs} = " + " ".join(("+ " if s > 0 else "- ") + t for s, t in terms).lstrip("+ ")
        evs = [ev(mid, doc, n, cur[n]) for n in need]
        tol = tolerance(doc, len(need))
        calc = {"expr": expr, "lhs": str(q2(cur[lhs].value)), "rhs": str(q2(rhs)), "diff": str(diff),
                "tolerance": str(tol)}
        if abs(diff) > tol:
            out.append(mk(r, "hit", str(year), f"{year} 年报表不满足 {expr}，差额 {diff} 万元", evs, calc))
        else:
            out.append(mk(r, "pass", str(year), f"{year} 年 {expr} 勾稽通过", evs, calc))
    if not out:
        out.append(mk(r, "skipped", "application", "未提供财务报表"))
    return out


@rule("FIN-001", "资产负债表平衡", "FIN", "high", "资产总计 = 负债合计 + 所有者权益合计（容差 0.01 万元）")
def fin001(r, ctx):
    return _identity(r, ctx, "资产总计", [(1, "负债合计"), (1, "所有者权益合计")])


@rule("FIN-002", "资产合计勾稽", "FIN", "high", "资产总计 = 流动资产合计 + 非流动资产合计")
def fin002(r, ctx):
    return _identity(r, ctx, "资产总计", [(1, "流动资产合计"), (1, "非流动资产合计")])


@rule("FIN-003", "负债合计勾稽", "FIN", "high", "负债合计 = 流动负债合计 + 非流动负债合计")
def fin003(r, ctx):
    return _identity(r, ctx, "负债合计", [(1, "流动负债合计"), (1, "非流动负债合计")])


@rule("FIN-004", "净利润勾稽", "FIN", "high", "净利润 = 利润总额 - 所得税费用")
def fin004(r, ctx):
    return _identity(r, ctx, "净利润", [(1, "利润总额"), (-1, "所得税费用")])


@rule("FIN-005", "利润总额勾稽", "FIN", "medium", "利润总额 = 营业利润 + 营业外收入 - 营业外支出")
def fin005(r, ctx):
    return _identity(r, ctx, "利润总额", [(1, "营业利润"), (1, "营业外收入"), (-1, "营业外支出")])


KEY_FIELDS = ["营业收入", "净利润", "资产总计", "负债合计", "所有者权益合计", "经营活动产生的现金流量净额"]


@rule("FIN-006", "关键科目缺失", "FIN", "high", f"报表本期须包含关键科目：{'、'.join(KEY_FIELDS)}")
def fin006(r, ctx):
    out = []
    for year, (mid, doc) in sorted(ctx.statements().items()):
        miss = [k for k in KEY_FIELDS if k not in doc.statement.get("cur", {})]
        if miss:
            out.append(mk(r, "hit", str(year), f"{year} 年报表缺少关键科目：{'、'.join(miss)}",
                          [Evidence(mid, doc.filename, None, k, "缺失") for k in miss], {"missing": miss}))
        else:
            out.append(mk(r, "pass", str(year), f"{year} 年关键科目齐全"))
    return out or [mk(r, "skipped", "application", "未提供财务报表")]


CROSS_FIELDS = ["资产总计", "负债合计", "所有者权益合计", "营业收入", "净利润"]


@rule("FIN-007", "跨期数据衔接", "FIN", "medium", "本年报表「上年年末/上期」列须与上年报表本期列一致（追溯调整需说明）")
def fin007(r, ctx):
    st = ctx.statements()
    out = []
    for y in sorted(st):
        if y - 1 not in st:
            continue
        mid_c, cur_doc = st[y]
        mid_p, prev_doc = st[y - 1]
        diffs, evs = [], []
        for f in CROSS_FIELDS:
            a = cur_doc.statement.get("prev", {}).get(f)
            b = prev_doc.statement.get("cur", {}).get(f)
            if a is None or b is None:
                continue
            d = q2(a.value - b.value)
            if abs(d) > AMOUNT_TOLERANCE:
                diffs.append({"field": f, f"{y}报表上期列": str(a.value), f"{y-1}报表本期列": str(b.value), "diff": str(d)})
                evs += [ev(mid_c, cur_doc, f"{f}(上期列)", a), ev(mid_p, prev_doc, f"{f}(本期列)", b)]
        if diffs:
            out.append(mk(r, "hit", f"{y-1}->{y}", f"{y} 年报表上期数与 {y-1} 年报表不一致：" +
                          "；".join(f"{x['field']} 差 {x['diff']}" for x in diffs), evs, {"diffs": diffs}))
        else:
            out.append(mk(r, "pass", f"{y-1}->{y}", f"{y-1}→{y} 跨期数据衔接一致"))
    return out or [mk(r, "skipped", "application", "仅一期报表，无法做跨期衔接")]



# ---------------------------------------------------------------- FIN：明细加总 = 合计（真实年报驱动新增，F-13/F-18）
def _stmt_rows(doc: ParsedDoc, stmt: str) -> list[dict]:
    return [r for r in getattr(doc, "rows", []) if r.get("stmt") == stmt]


def _find(rows: list[dict], name: str, after: int = -1) -> int | None:
    for i, r in enumerate(rows):
        if i > after and r["name"] == name and not r["sub"]:
            return i
    return None


def _contrib(r: dict, col: str) -> Decimal:
    # 「减：库存股」有的公司填正数（靠「减」表示扣除），有的直接填括号负数（万科）；后者已带符号，不再取反（F-19）
    v = r[col]
    return v if (r["sign"] < 0 and v < 0) else r["sign"] * v


def _sum_check(rows, total_name, start_anchor, col, exclude=(), include_anchor=False):
    """合计行 = (起点锚行, 合计行) 之间所有非「其中」明细行之和（「减：」项取负）。返回 None 表示无法校验。"""
    ti = _find(rows, total_name)
    if ti is None or rows[ti][col] is None:
        return None
    si = -1
    if start_anchor:
        si = _find(rows, start_anchor)
        if si is None or si > ti:
            return None
    lo = si if include_anchor and si >= 0 else si + 1
    items = [r for r in rows[lo:ti] if not r["sub"] and r[col] is not None and r["name"] not in exclude]
    if not items:
        return None
    total = sum((_contrib(r, col) for r in items), D(0))
    return rows[ti], items, total


def _detail_rule(r: RuleDef, ctx: Context, stmt: str, specs: list[tuple]) -> list[RuleResult]:
    out = []
    for year, (mid, doc) in sorted(ctx.statements().items()):
        rows = _stmt_rows(doc, stmt)
        checks, bad, evs = [], [], []
        for total_name, anchor, *opt in specs:
            for col, label in (("cur", "本期"), ("prev", "上期")):
                res = _sum_check(rows, total_name, anchor, col, include_anchor=bool(opt and opt[0]))
                if res is None:
                    continue
                trow, items, total = res
                tol = tolerance(doc, len(items) + 1)
                diff = q2(trow[col] - total)
                c = {"check": f"{total_name}({label}) = Σ明细({len(items)}项)", "total": str(q2(trow[col])),
                     "sum_of_items": str(q2(total)), "diff": str(diff), "tolerance": str(tol)}
                checks.append(c)
                if abs(diff) > tol:
                    bad.append(c)
                    evs.append(Evidence(mid, doc.filename, trow["page"], f"{total_name}({label})",
                                        str(q2(trow[col])), trow["line"]))
        if not checks:
            out.append(mk(r, "skipped", str(year), "报表未列示可加总的明细行，无法校验"))
        elif bad:
            out.append(mk(r, "hit", str(year), f"{year} 年明细加总与合计不符：" +
                          "；".join(f"{b['check']} 差 {b['diff']} 万元" for b in bad), evs, {"checks": checks}))
        else:
            out.append(mk(r, "pass", str(year), f"{year} 年 {len(checks)} 项明细加总勾稽通过", calc={"checks": checks}))
    return out or [mk(r, "skipped", "application", "未提供财务报表")]


@rule("FIN-008", "资产明细加总", "FIN", "high", "流动资产合计 = Σ流动资产明细；非流动资产合计 = Σ非流动资产明细（「其中」子项不重复计入）")
def fin008(r, ctx):
    return _detail_rule(r, ctx, "BS", [("流动资产合计", None), ("非流动资产合计", "流动资产合计")])


@rule("FIN-009", "负债明细加总", "FIN", "high", "流动负债合计 = Σ流动负债明细；非流动负债合计 = Σ非流动负债明细")
def fin009(r, ctx):
    return _detail_rule(r, ctx, "BS", [("流动负债合计", "资产总计"), ("非流动负债合计", "流动负债合计")])


@rule("FIN-010", "所有者权益明细加总", "FIN", "high", "归母权益合计 = 股本 + 资本公积 − 库存股 + …；所有者权益合计 = 归母权益 + 少数股东权益")
def fin010(r, ctx):
    out = []
    for year, (mid, doc) in sorted(ctx.statements().items()):
        rows = _stmt_rows(doc, "BS")
        has_parent = _find(rows, "归属于母公司所有者权益合计") is not None
        specs = [("归属于母公司所有者权益合计", "负债合计")] if has_parent else [("所有者权益合计", "负债合计")]
        if has_parent:
            specs.append(("所有者权益合计", "归属于母公司所有者权益合计", True))  # = 归母 + 少数股东权益
        sub = Context(ctx.app, [(mid, doc)], ctx.thresholds)
        out += _detail_rule(r, sub, "BS", specs)
    return out or [mk(r, "skipped", "application", "未提供财务报表")]


@rule("FIN-011", "现金流量表勾稽", "FIN", "high", "各活动流入/流出小计 = Σ明细；净额 = 流入 − 流出；净增加额 = 三项净额 + 汇率影响；期末 = 期初 + 净增加额")
def fin011(r, ctx):
    out = []
    acts = [("经营", None), ("投资", "经营活动产生的现金流量净额"), ("筹资", "投资活动产生的现金流量净额")]
    for year, (mid, doc) in sorted(ctx.statements().items()):
        rows = _stmt_rows(doc, "CF")
        cur = doc.statement.get("cur", {})
        checks, bad, evs = [], [], []

        def add(name, lhs_row_name, lhs, rhs, n, page_fv, col_label):
            tol = tolerance(doc, n)
            diff = q2(lhs - rhs)
            c = {"check": f"{name}({col_label})", "lhs": str(q2(lhs)), "rhs": str(q2(rhs)), "diff": str(diff), "tolerance": str(tol)}
            checks.append(c)
            if abs(diff) > tol:
                bad.append(c)
                if page_fv:
                    evs.append(Evidence(mid, doc.filename, page_fv["page"], lhs_row_name, str(q2(lhs)), page_fv["line"]))

        for col, label in (("cur", "本期"), ("prev", "上期")):
            for act, anchor in acts:
                inn = _sum_check(rows, f"{act}活动现金流入小计", anchor, col)
                outf = _sum_check(rows, f"{act}活动现金流出小计", f"{act}活动现金流入小计", col)
                for res, nm in ((inn, f"{act}活动现金流入小计"), (outf, f"{act}活动现金流出小计")):
                    if res:
                        add(f"{nm} = Σ明细", nm, res[0][col], res[2], len(res[1]) + 1, res[0], label)
                ni = _find(rows, f"{act}活动产生的现金流量净额")
                if inn and outf and ni is not None and rows[ni][col] is not None:
                    add(f"{act}活动净额 = 流入 − 流出", f"{act}活动产生的现金流量净额", rows[ni][col],
                        inn[0][col] - outf[0][col], 3, rows[ni], label)
            idx = {n: _find(rows, n) for n in ["经营活动产生的现金流量净额", "投资活动产生的现金流量净额", "筹资活动产生的现金流量净额",
                                              "汇率变动对现金及现金等价物的影响", "现金及现金等价物净增加额",
                                              "期初现金及现金等价物余额", "期末现金及现金等价物余额"]}
            val = {n: (rows[i][col] if i is not None else None) for n, i in idx.items()}
            if all(val[n] is not None for n in list(val)[:3]) and val["现金及现金等价物净增加额"] is not None:
                rhs = val["经营活动产生的现金流量净额"] + val["投资活动产生的现金流量净额"] + val["筹资活动产生的现金流量净额"] + (val["汇率变动对现金及现金等价物的影响"] or D(0))
                add("净增加额 = 三项净额 + 汇率影响", "现金及现金等价物净增加额", val["现金及现金等价物净增加额"], rhs, 5,
                    rows[idx["现金及现金等价物净增加额"]], label)
            if val["期末现金及现金等价物余额"] is not None and val["期初现金及现金等价物余额"] is not None and val["现金及现金等价物净增加额"] is not None:
                add("期末 = 期初 + 净增加额", "期末现金及现金等价物余额", val["期末现金及现金等价物余额"],
                    val["期初现金及现金等价物余额"] + val["现金及现金等价物净增加额"], 3, rows[idx["期末现金及现金等价物余额"]], label)
        if not checks:
            out.append(mk(r, "skipped", str(year), "现金流量表未列示小计/净增加额，无法校验"))
        elif bad:
            out.append(mk(r, "hit", str(year), f"{year} 年现金流量表勾稽不符：" + "；".join(f"{b['check']} 差 {b['diff']} 万元" for b in bad),
                          evs, {"checks": checks}))
        else:
            out.append(mk(r, "pass", str(year), f"{year} 年现金流量表 {len(checks)} 项勾稽通过", calc={"checks": checks}))
    return out or [mk(r, "skipped", "application", "未提供财务报表")]


# ---------------------------------------------------------------- RISK：风险预警
def _latest_pair(ctx, field_name):
    mid, doc = ctx.latest_statement()
    if doc is None:
        return None
    c = doc.statement.get("cur", {}).get(field_name)
    p = doc.statement.get("prev", {}).get(field_name)
    return mid, doc, c, p


@rule("RISK-001", "营业收入同比恶化", "RISK", "medium", "最新年度营业收入同比下降 >30% 为 medium，>50% 为 high")
def risk001(r, ctx):
    x = _latest_pair(ctx, "营业收入")
    if not x or x[2] is None or x[3] is None or x[3].value == 0:
        return [mk(r, "skipped", "application", "缺少本期或上期营业收入")]
    mid, doc, c, p = x
    chg = (c.value - p.value) / p.value
    calc = {"expr": "(本期-上期)/上期", "value": pct(chg)}
    evs = [ev(mid, doc, "营业收入(本期)", c), ev(mid, doc, "营业收入(上期)", p)]
    th_m, th_h = ctx.thresholds["revenue_drop_medium"], ctx.thresholds["revenue_drop_high"]
    if -chg > th_h:
        return [mk(r, "hit", str(doc.year), f"营业收入同比 {pct(chg)}，降幅超过 {pct(th_h)}", evs, calc, "high")]
    if -chg > th_m:
        return [mk(r, "hit", str(doc.year), f"营业收入同比 {pct(chg)}，降幅超过 {pct(th_m)}", evs, calc)]
    return [mk(r, "pass", str(doc.year), f"营业收入同比 {pct(chg)}", evs, calc)]


@rule("RISK-002", "资产负债率偏高", "RISK", "medium", "资产负债率 >70% 为 medium，>85% 为 high")
def risk002(r, ctx):
    mid, doc = ctx.latest_statement()
    cur = doc.statement.get("cur", {}) if doc else {}
    if "负债合计" not in cur or "资产总计" not in cur or cur["资产总计"].value == 0:
        return [mk(r, "skipped", "application", "缺少负债合计/资产总计")]
    ratio = cur["负债合计"].value / cur["资产总计"].value
    evs = [ev(mid, doc, "负债合计", cur["负债合计"]), ev(mid, doc, "资产总计", cur["资产总计"])]
    calc = {"expr": "负债合计/资产总计", "value": pct(ratio)}
    if ratio > ctx.thresholds["debt_ratio_high"]:
        return [mk(r, "hit", str(doc.year), f"资产负债率 {pct(ratio)}，高于 {pct(ctx.thresholds['debt_ratio_high'])}", evs, calc, "high")]
    if ratio > ctx.thresholds["debt_ratio_medium"]:
        return [mk(r, "hit", str(doc.year), f"资产负债率 {pct(ratio)}，高于 {pct(ctx.thresholds['debt_ratio_medium'])}", evs, calc)]
    return [mk(r, "pass", str(doc.year), f"资产负债率 {pct(ratio)}", evs, calc)]


@rule("RISK-003", "盈利恶化", "RISK", "medium", "净利润由盈转亏为 medium，连续两年亏损为 high")
def risk003(r, ctx):
    x = _latest_pair(ctx, "净利润")
    if not x or x[2] is None or x[3] is None:
        return [mk(r, "skipped", "application", "缺少本期或上期净利润")]
    mid, doc, c, p = x
    evs = [ev(mid, doc, "净利润(本期)", c), ev(mid, doc, "净利润(上期)", p)]
    if c.value < 0 and p.value < 0:
        return [mk(r, "hit", str(doc.year), "连续两年净利润为负", evs, severity="high")]
    if c.value < 0 <= p.value:
        return [mk(r, "hit", str(doc.year), f"净利润由 {q2(p.value)} 转为 {q2(c.value)} 万元（由盈转亏）", evs)]
    return [mk(r, "pass", str(doc.year), "净利润未出现由盈转亏", evs)]


@rule("RISK-004", "经营现金流持续为负", "RISK", "medium", "经营活动现金流量净额连续两年为负")
def risk004(r, ctx):
    x = _latest_pair(ctx, "经营活动产生的现金流量净额")
    if not x or x[2] is None or x[3] is None:
        return [mk(r, "skipped", "application", "缺少经营现金流数据")]
    mid, doc, c, p = x
    evs = [ev(mid, doc, "经营现金流(本期)", c), ev(mid, doc, "经营现金流(上期)", p)]
    if c.value < 0 and p.value < 0:
        return [mk(r, "hit", str(doc.year), f"经营现金流连续两年为负（{q2(p.value)} → {q2(c.value)}），还款来源存疑", evs)]
    return [mk(r, "pass", str(doc.year), "经营现金流未连续为负", evs)]


@rule("RISK-005", "担保额占保证人净资产比例过高", "RISK", "high", "本次担保金额 / 保证人净资产 > 50%")
def risk005(r, ctx):
    mid, g = ctx.first("guarantee_letter")
    if g is None:
        return [mk(r, "skipped", "application", "无保证担保函")]
    a, n = g.fields.get("amount"), g.fields.get("net_assets")
    if a is None or n is None or n.value <= 0:
        return [mk(r, "skipped", "application", "担保函未披露担保金额或保证人净资产", [ev(mid, g, "净资产", n)])]
    ratio = a.value / n.value
    evs = [ev(mid, g, "担保金额", a), ev(mid, g, "保证人净资产", n)]
    calc = {"expr": "担保金额/保证人净资产", "value": pct(ratio)}
    if ratio > ctx.thresholds["guarantee_to_net_assets_high"]:
        return [mk(r, "hit", "application", f"担保金额占保证人净资产 {pct(ratio)}，代偿能力不足", evs, calc)]
    return [mk(r, "pass", "application", f"担保金额占保证人净资产 {pct(ratio)}", evs, calc)]


@rule("RISK-006", "保证人担保总敞口过高", "RISK", "high", "(保证人对外担保余额 + 本次担保) / 保证人净资产 > 100%")
def risk006(r, ctx):
    mid, g = ctx.first("guarantee_letter")
    if g is None:
        return [mk(r, "skipped", "application", "无保证担保函")]
    a, n, o = g.fields.get("amount"), g.fields.get("net_assets"), g.fields.get("outstanding")
    if a is None or n is None or o is None or n.value <= 0:
        return [mk(r, "skipped", "application", "担保函信息不全")]
    ratio = (a.value + o.value) / n.value
    evs = [ev(mid, g, "担保金额", a), ev(mid, g, "对外担保余额", o), ev(mid, g, "保证人净资产", n)]
    calc = {"expr": "(对外担保余额+本次担保)/净资产", "value": pct(ratio)}
    if ratio > ctx.thresholds["guarantor_total_exposure_high"]:
        return [mk(r, "hit", "application", f"保证人担保总敞口为净资产的 {pct(ratio)}", evs, calc)]
    return [mk(r, "pass", "application", f"保证人担保总敞口为净资产的 {pct(ratio)}", evs, calc)]


@rule("RISK-007", "申请额度与经营规模不匹配", "RISK", "medium", "申请金额 / 最新年度营业收入 > 30%")
def risk007(r, ctx):
    mid, doc = ctx.latest_statement()
    rev = doc.statement.get("cur", {}).get("营业收入") if doc else None
    if rev is None or rev.value <= 0:
        return [mk(r, "skipped", "application", "缺少营业收入")]
    amt = D(str(ctx.app["amount_wan"]))
    ratio = amt / rev.value
    evs = [Evidence(None, "申请单", None, "申请金额", str(amt)), ev(mid, doc, "营业收入", rev)]
    calc = {"expr": "申请金额/营业收入", "value": pct(ratio)}
    if ratio > ctx.thresholds["loan_to_revenue_medium"]:
        return [mk(r, "hit", "application", f"申请金额为年营业收入的 {pct(ratio)}，额度偏大", evs, calc)]
    return [mk(r, "pass", "application", f"申请金额为年营业收入的 {pct(ratio)}", evs, calc)]


# ---------------------------------------------------------------- CON：一致性
def _collect(ctx, field_name, types):
    vals = [Evidence(None, "申请单", None, field_name, str(ctx.app.get(field_name, "")))]
    for t in types:
        for mid, d in ctx.of_type(t):
            fv = d.fields.get(field_name)
            if fv is not None:
                vals.append(ev(mid, d, f"{field_name}@{d.doc_type}", fv))
    return vals


@rule("CON-001", "企业名称一致性", "CON", "high", "申请单、申请书、营业执照、征信授权书、报表编制单位的企业名称须一致")
def con001(r, ctx):
    vals = _collect(ctx, "company_name", ["loan_application", "business_license", "credit_authorization", "financial_statement"])
    distinct = sorted({e.value for e in vals})
    if len(distinct) > 1:
        return [mk(r, "hit", "application", f"企业名称不一致：{' / '.join(distinct)}", vals)]
    return [mk(r, "pass", "application", "企业名称一致", vals)]


@rule("CON-002", "统一社会信用代码一致性", "CON", "high", "申请单、申请书、营业执照的统一社会信用代码须一致")
def con002(r, ctx):
    vals = _collect(ctx, "credit_code", ["loan_application", "business_license"])
    distinct = sorted({e.value for e in vals})
    if len(distinct) > 1:
        return [mk(r, "hit", "application", f"统一社会信用代码不一致：{' / '.join(distinct)}", vals)]
    return [mk(r, "pass", "application", "统一社会信用代码一致", vals)]


@rule("CON-003", "担保函要素匹配", "CON", "high", "担保函被担保人须为申请人，且担保金额 ≥ 申请金额")
def con003(r, ctx):
    mid, g = ctx.first("guarantee_letter")
    if g is None:
        return [mk(r, "skipped", "application", "无保证担保函")]
    problems, evs = [], []
    debtor, amt = g.fields.get("debtor"), g.fields.get("amount")
    evs += [ev(mid, g, "被担保人", debtor), ev(mid, g, "担保金额", amt)]
    if debtor is None or debtor.value != ctx.app["company_name"]:
        problems.append(f"被担保人「{debtor.value if debtor else '未识别'}」≠ 申请人「{ctx.app['company_name']}」")
    app_amt = D(str(ctx.app["amount_wan"]))
    if amt is None or amt.value < app_amt:
        problems.append(f"担保金额 {amt.value if amt else '未识别'} < 申请金额 {app_amt}")
    if problems:
        return [mk(r, "hit", "application", "；".join(problems), evs)]
    return [mk(r, "pass", "application", "担保函被担保人与金额匹配", evs)]


@rule("CON-004", "营业期限覆盖贷款期限", "CON", "medium", "营业执照营业期限须覆盖贷款到期日（申请日 + 借款期限）")
def con004(r, ctx):
    mid, lic = ctx.first("business_license")
    if lic is None or "term" not in lic.fields:
        return [mk(r, "skipped", "application", "无营业执照或未识别营业期限")]
    end = parse_license_end(lic.fields["term"].value)
    maturity = add_months(date.fromisoformat(ctx.app["apply_date"]), int(ctx.app["term_months"]))
    evs = [ev(mid, lic, "营业期限", lic.fields["term"]),
           Evidence(None, "申请单", None, "贷款到期日(推算)", maturity.isoformat())]
    if end is not None and end < maturity:
        return [mk(r, "hit", "application", f"营业期限至 {end}，早于贷款到期日 {maturity}", evs,
                   {"license_end": str(end), "loan_maturity": str(maturity)})]
    return [mk(r, "pass", "application", f"营业期限覆盖贷款到期日 {maturity}", evs)]


@rule("CON-005", "申请金额一致性", "CON", "high", "申请单、借款申请书、股东会决议中的申请金额须一致")
def con005(r, ctx):
    vals = [Evidence(None, "申请单", None, "amount", str(q2(D(str(ctx.app["amount_wan"])))))]
    for t in ["loan_application", "board_resolution"]:
        for mid, d in ctx.of_type(t):
            fv = d.fields.get("amount")
            if fv is not None:
                vals.append(Evidence(mid, d.filename, fv.page, f"amount@{t}", str(q2(fv.value)), fv.line))
    distinct = sorted({e.value for e in vals})
    if len(distinct) > 1:
        return [mk(r, "hit", "application", f"申请金额不一致：{' / '.join(distinct)} 万元", vals)]
    return [mk(r, "pass", "application", "申请金额一致", vals)]


@rule("CON-006", "担保方式一致性", "CON", "medium", "申请单与借款申请书的担保方式须一致")
def con006(r, ctx):
    mid, a = ctx.first("loan_application")
    if a is None or "guarantee_type" not in a.fields:
        return [mk(r, "skipped", "application", "无借款申请书或未识别担保方式")]
    fv = a.fields["guarantee_type"]
    evs = [Evidence(None, "申请单", None, "guarantee_type", ctx.app["guarantee_type"]), ev(mid, a, "担保方式@申请书", fv)]
    if fv.value != ctx.app["guarantee_type"]:
        return [mk(r, "hit", "application", f"担保方式不一致：申请单「{ctx.app['guarantee_type']}」/ 申请书「{fv.value}」", evs)]
    return [mk(r, "pass", "application", "担保方式一致", evs)]


# ---------------------------------------------------------------- 执行入口
def load_rules_config(path=RULES_CONFIG_PATH) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def catalog() -> list[dict]:
    return [{"rule_id": r.rule_id, "name": r.name, "category": r.category, "severity": r.severity,
             "description": r.description} for r in REGISTRY]


def run_rules(app: dict, docs: list[tuple[int, ParsedDoc]], config: dict | None = None) -> list[RuleResult]:
    config = config or load_rules_config()
    th = {k: D(v) for k, v in config["thresholds"].items()}
    ctx = Context(app=app, docs=docs, thresholds=th)
    out = []
    for r in REGISTRY:
        if r.rule_id in config.get("disabled", []):
            continue
        try:
            out.extend(r.fn(r, ctx))
        except Exception as e:  # 单条规则异常不影响整体预审，记为 skipped 并保留原因
            out.append(mk(r, "skipped", "application", f"规则执行异常：{type(e).__name__}: {e}"))
    return out
