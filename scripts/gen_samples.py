"""生成脱敏模拟申贷材料（sample）。

- 每家企业：借款申请书 / 营业执照 / 近两年审计报告(财务报表) / 担保函 / 征信授权书 / 股东会决议
- 数值由会计恒等式推导，再按「预埋缺陷」定点篡改，缺陷清单同时写入金标（data/eval/gold_samples.json 手工维护）
- 输出 txt（源）与 pdf（演示/入库默认用 pdf，走真实 PDF 解析链路）
所有企业、人名、代码均为虚构，页眉标注「样例材料 sample」。
"""
from __future__ import annotations

import json
import shutil
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "samples"
FONT = "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"
D = Decimal
Q = D("0.01")
BANNER = "【样例材料 sample｜脱敏模拟，非真实企业，仅供预审系统演示与评测】"


def q(x) -> Decimal:
    return D(str(x)).quantize(Q, rounding=ROUND_HALF_UP)


def fmt(x: Decimal) -> str:
    x = q(x)
    s = f"{abs(x):,.2f}"
    return f"({s})" if x < 0 else s  # 负数用括号，模拟真实报表习惯


def build_year(rev, cost_ratio, other_inc, other_exp, tax_rate, total_assets, debt_ratio, cur_asset_ratio,
               cur_liab_ratio, paid_in, ocf, icf, fcf, opex_ratio=D("0.12")):
    rev = q(rev)
    cost = q(rev * D(cost_ratio))
    op_profit = q(rev - cost - rev * D(opex_ratio))
    profit_total = q(op_profit + D(other_inc) - D(other_exp))
    tax = q(max(profit_total, D(0)) * D(tax_rate))
    net = q(profit_total - tax)
    ta = q(total_assets)
    ca = q(ta * D(cur_asset_ratio))
    nca = q(ta - ca)
    cash = q(ca * D("0.30"))
    ar = q(ca * D("0.40"))
    inv = q(ca - cash - ar)
    fixed = q(nca * D("0.80"))
    intang = q(nca - fixed)
    tl = q(ta * D(debt_ratio))
    cl = q(tl * D(cur_liab_ratio))
    ncl = q(tl - cl)
    stb = q(cl * D("0.45"))
    ap = q(cl - stb)
    ltb = ncl
    eq = q(ta - tl)
    paid = q(paid_in)
    retained = q(eq - paid)
    return {
        "货币资金": cash, "应收账款": ar, "存货": inv, "流动资产合计": ca,
        "固定资产": fixed, "无形资产": intang, "非流动资产合计": nca, "资产总计": ta,
        "短期借款": stb, "应付账款": ap, "流动负债合计": cl, "长期借款": ltb, "非流动负债合计": ncl,
        "负债合计": tl, "实收资本": paid, "未分配利润": retained, "所有者权益合计": eq,
        "负债和所有者权益总计": ta,
        "营业收入": rev, "营业成本": cost, "营业利润": op_profit, "营业外收入": q(other_inc),
        "营业外支出": q(other_exp), "利润总额": profit_total, "所得税费用": tax, "净利润": net,
        "经营活动产生的现金流量净额": q(ocf), "投资活动产生的现金流量净额": q(icf),
        "筹资活动产生的现金流量净额": q(fcf),
    }


BS = ["货币资金", "应收账款", "存货", "流动资产合计", "固定资产", "无形资产", "非流动资产合计", "资产总计",
      "短期借款", "应付账款", "流动负债合计", "长期借款", "非流动负债合计", "负债合计", "实收资本", "未分配利润",
      "所有者权益合计", "负债和所有者权益总计"]
IS = ["营业收入", "营业成本", "营业利润", "营业外收入", "营业外支出", "利润总额", "所得税费用", "净利润"]
CF = ["经营活动产生的现金流量净额", "投资活动产生的现金流量净额", "筹资活动产生的现金流量净额"]


def table(rows, cur, prev, h1, h2):
    lines = [f"| 项目 | {h1} | {h2} |"]
    for r in rows:
        lines.append(f"| {r} | {fmt(cur[r])} | {fmt(prev[r])} |")
    return "\n".join(lines)


def statement_doc(co, year, cur, prev, notes):
    p1 = f"""{co['name']}
{year} 年度审计报告及财务报表
报告编号：{co['short']}-AR-{year}
审计机构：某会计师事务所（特殊普通合伙）（脱敏）
审计意见：{notes.get('opinion', '标准无保留意见')}
我们审计了{co['name']}（以下简称“公司”）财务报表，包括 {year} 年 12 月 31 日的资产负债表，{year} 年度的利润表、现金流量表以及相关财务报表附注。
金额单位：人民币万元"""
    p2 = f"""资产负债表
编制单位：{co['name']}  报表日期：{year}-12-31  单位：万元
{table(BS, cur, prev, '期末余额', '上年年末余额')}"""
    p3 = f"""利润表
编制单位：{co['name']}  报表期间：{year} 年度  单位：万元
{table(IS, cur, prev, '本期金额', '上期金额')}

现金流量表（摘要）
{table(CF, cur, prev, '本期金额', '上期金额')}"""
    p4 = "财务报表附注（节选）\n" + "\n".join(f"{i+1}. {t}" for i, t in enumerate(notes["items"]))
    return [p1, p2, p3, p4]


def write_doc(co_dir: Path, fname: str, pages: list[str]):
    txt_dir, pdf_dir = co_dir / "txt", co_dir / "pdf"
    txt_dir.mkdir(parents=True, exist_ok=True)
    pdf_dir.mkdir(parents=True, exist_ok=True)
    body = []
    for i, p in enumerate(pages, 1):
        body.append(f"=== 第{i}页 ===\n{BANNER}\n{p.strip()}\n")
    (txt_dir / f"{fname}.txt").write_text("\n".join(body), encoding="utf-8")
    from fpdf import FPDF
    pdf = FPDF()
    pdf.add_font("cjk", "", FONT, collection_font_number=2)
    pdf.set_auto_page_break(auto=True, margin=12)
    for p in pages:
        pdf.add_page()
        pdf.set_font("cjk", size=8)
        pdf.multi_cell(0, 5, BANNER, new_x="LMARGIN", new_y="NEXT")
        pdf.set_font("cjk", size=10)
        for line in p.strip().splitlines():
            pdf.multi_cell(0, 6, line if line.strip() else " ", new_x="LMARGIN", new_y="NEXT")
    pdf.output(str(pdf_dir / f"{fname}.pdf"))


def license_doc(co):
    lic = co["license"]
    return [f"""营业执照
（副本）
统一社会信用代码：{lic.get('code', co['code'])}
名称：{lic.get('name', co['name'])}
类型：有限责任公司
法定代表人：{co['legal_rep']}
注册资本：{co['reg_capital']} 万元人民币
成立日期：{co['founded']}
营业期限：{lic['term']}
住所：{co['address']}
经营范围：{co['scope']}
登记机关：某市市场监督管理局（脱敏）
核发日期：{lic.get('issued', '2024-05-20')}"""]


def application_doc(co):
    a = co["app"]
    return [f"""流动资金借款申请书
申请日期：{a['date']}
申请人：{co['name']}
统一社会信用代码：{co['code']}
法定代表人：{co['legal_rep']}
申请金额：{a['amount']} 万元
借款期限：{a['term_months']} 个月
贷款品种：{a['product']}
担保方式：{a['guarantee_type']}
借款用途：{a['purpose']}
还款来源：{a['repay_source']}
经营概况：{a['overview']}
申请人（盖章）：已盖章  经办人：{a['handler']}"""]


def guarantee_doc(co):
    g = co["guarantee"]
    return [f"""保证担保函
致：某商业银行（脱敏）杭州分行
鉴于被担保人{g.get('debtor', co['name'])}（统一社会信用代码：{co['code']}）拟向贵行申请流动资金贷款，
保证人{g['guarantor']}自愿为上述债务提供连带责任保证。
担保金额：{g['amount']} 万元
保证期间：主债务履行期届满之日起三年
保证人基本财务信息：截至 2025-12-31，保证人资产总额 {g['ga']} 万元，净资产 {g['net_assets']} 万元。
保证人对外担保余额：{g.get('outstanding', '0.00')} 万元
保证人（盖章）：已盖章  日期：{g['date']}"""]


def auth_doc(co):
    c = co["auth"]
    return [f"""企业征信查询授权书
授权人：{co['name']}
统一社会信用代码：{co['code']}
被授权人：某商业银行（脱敏）
授权事项：同意被授权人向金融信用信息基础数据库查询本企业信用报告，用于贷款审批及贷后管理。
授权期限：自授权日期起至业务终结
授权日期：{c['date']}
授权人签章：{c.get('signed', '已签章')}"""]


def board_doc(co):
    a = co["app"]
    return [f"""股东会决议
公司名称：{co['name']}
会议时间：{a['board_date']}
出席股东：全体股东（代表 100% 表决权）
决议事项：同意公司向某商业银行（脱敏）申请流动资金贷款 {a['amount']} 万元，期限 {a['term_months']} 个月，担保方式为{a['guarantee_type']}。
表决结果：同意 100%，反对 0%，弃权 0%
全体股东签字：已签字"""]


# ----------------------------- 企业规格 -----------------------------
COMPANIES = {
    "A_huaheng": {
        "name": "华衡精密机械有限公司", "short": "HH", "code": "91330106MA2H8K3Q1A", "legal_rep": "周某明",
        "reg_capital": "5,000.00", "founded": "2012-06-18", "address": "浙江省杭州市某区某路 88 号（脱敏）",
        "scope": "数控机床、精密零部件的研发、制造与销售；货物进出口。",
        "license": {"term": "2012-06-18 至 长期"},
        "app": {"date": "2026-10-20", "amount": "1,500.00", "term_months": 12, "product": "流动资金贷款",
                "guarantee_type": "保证", "purpose": "采购数控机床原材料（钢材、铝锭）及支付上游供应商货款",
                "repay_source": "主营业务销售回款", "board_date": "2026-10-12", "handler": "王某",
                "overview": "公司主营精密数控机床，2025 年营业收入同比增长约 9.8%，订单主要来自新能源汽车零部件客户。"},
        "guarantee": {"guarantor": "杭州衡远控股有限公司", "amount": "1,500.00", "ga": "15,600.00",
                      "net_assets": "8,000.00", "date": "2026-10-15", "outstanding": "2,000.00"},
        "auth": {"date": "2026-10-16"},
        "docs": ["application", "license", "fs2024", "fs2025", "guarantee", "auth", "board"],
        "years": {
            2023: dict(rev="15200", cost_ratio="0.70", other_inc="40", other_exp="10", tax_rate="0.15", total_assets="20500",
                       debt_ratio="0.56", cur_asset_ratio="0.58", cur_liab_ratio="0.70", paid_in="5000", ocf="1650", icf="-900", fcf="-300"),
            2024: dict(rev="16980", cost_ratio="0.70", other_inc="35", other_exp="12", tax_rate="0.15", total_assets="22100",
                       debt_ratio="0.55", cur_asset_ratio="0.58", cur_liab_ratio="0.70", paid_in="5000", ocf="1820", icf="-1100", fcf="-260"),
            2025: dict(rev="18650", cost_ratio="0.69", other_inc="50", other_exp="15", tax_rate="0.15", total_assets="24300",
                       debt_ratio="0.54", cur_asset_ratio="0.59", cur_liab_ratio="0.70", paid_in="5000", ocf="2150", icf="-1300", fcf="-420"),
        },
        "notes": {
            2024: ["主营业务：精密数控机床及零部件，境内销售占比 91.0%。",
                   "前五大客户合计占营业收入 44.1%，第一大客户为某新能源整车厂（脱敏），占 17.5%。",
                   "受限资产：账面价值 1,260.00 万元的厂房已抵押给某商业银行（脱敏）作为短期借款担保。",
                   "对外担保：截至报告期末，公司无对外担保。", "重大诉讼：报告期内无重大诉讼、仲裁事项。"],
            2025: ["主营业务：精密数控机床及零部件，境内销售占比 89.6%，出口主要面向东南亚。",
                   "前五大客户合计占营业收入 46.3%，第一大客户为某新能源整车厂（脱敏），占 18.2%。",
                   "受限资产：账面价值 1,180.00 万元的厂房已抵押给某商业银行（脱敏）作为短期借款担保。",
                   "对外担保：截至报告期末，公司无对外担保。",
                   "重大诉讼：报告期内无重大诉讼、仲裁事项。",
                   "研发投入：本年研发费用 932.50 万元，占营业收入 5.0%。"],
        },
    },
    "B_jianglan": {
        "name": "江岚新材料科技有限公司", "short": "JL", "code": "91330110MA27R5PX6C", "legal_rep": "林某华",
        "reg_capital": "3,000.00", "founded": "2016-03-09", "address": "浙江省杭州市某开发区某街 12 号（脱敏）",
        "scope": "改性塑料、复合材料的研发、生产与销售。",
        "license": {"term": "2016-03-09 至 2046-03-08"},
        "app": {"date": "2026-10-22", "amount": "800.00", "term_months": 12, "product": "流动资金贷款",
                "guarantee_type": "保证", "purpose": "补充日常经营周转资金，支付原材料（聚丙烯粒料）采购款",
                "repay_source": "销售回款及股东增资", "board_date": "2026-10-10", "handler": "陈某",
                "overview": "受下游家电客户订单下滑影响，2025 年营业收入较上年下降，公司正在开拓汽车内饰客户。"},
        "guarantee": None,
        "auth": None,
        "docs": ["application", "license", "fs2024", "fs2025"],
        "years": {
            2023: dict(rev="9100", cost_ratio="0.78", other_inc="20", other_exp="5", tax_rate="0.25", total_assets="8600",
                       debt_ratio="0.52", cur_asset_ratio="0.62", cur_liab_ratio="0.80", paid_in="3000", ocf="520", icf="-300", fcf="-100"),
            2024: dict(rev="9800", cost_ratio="0.78", other_inc="18", other_exp="6", tax_rate="0.25", total_assets="9100",
                       debt_ratio="0.55", cur_asset_ratio="0.62", cur_liab_ratio="0.80", paid_in="3000", ocf="610", icf="-350", fcf="-120"),
            2025: dict(rev="5600", cost_ratio="0.86", other_inc="15", other_exp="20", tax_rate="0.25", total_assets="8800",
                       debt_ratio="0.63", cur_asset_ratio="0.60", cur_liab_ratio="0.82", paid_in="3000", ocf="210", icf="-150", fcf="80",
                       opex_ratio="0.20"),
        },
        "notes": {
            2024: ["主营业务：改性聚丙烯、玻纤增强材料，下游以家电为主。",
                   "前五大客户合计占营业收入 63.0%，客户集中度较高。",
                   "对外担保：无。", "重大诉讼：无。"],
            2025: ["主营业务：改性聚丙烯、玻纤增强材料，下游家电客户订单较上年明显下降。",
                   "前五大客户合计占营业收入 71.5%，第一大客户占 32.0%。",
                   "存货跌价：本年计提存货跌价准备 186.00 万元。",
                   "对外担保：无。",
                   "重大诉讼：公司与某供应商存在货款纠纷，涉诉金额 96.00 万元，目前一审审理中。"],
        },
        # 预埋缺陷：2025 年所有者权益合计 +120（资产负债表不平）
        "defects": [("fs2025", "cur", "所有者权益合计", "120")],
        # 补件包：补交担保函、征信授权书、更正后的 2025 年报（用于演示 need_supplement → 再预审）
        "supplement": {
            "guarantee": {"guarantor": "杭州江岚控股有限公司", "amount": "800.00", "ga": "7,900.00",
                          "net_assets": "3,500.00", "date": "2026-10-30", "outstanding": "600.00"},
            "auth": {"date": "2026-10-30"},
            "docs": ["guarantee", "auth", "fs2025"],
        },
    },
    "C_ruifeng": {
        "name": "瑞丰商贸有限公司", "short": "RF", "code": "91330102MA2C9D7W4K", "legal_rep": "赵某强",
        "reg_capital": "2,000.00", "founded": "2015-11-02", "address": "浙江省杭州市某区某大道 501 号（脱敏）",
        "scope": "建材、钢材、五金交电的批发与零售。",
        "license": {"term": "2015-11-02 至 长期", "name": "瑞丰商贸（杭州）有限公司"},
        "app": {"date": "2026-10-25", "amount": "3,000.00", "term_months": 12, "product": "流动资金贷款",
                "guarantee_type": "保证", "purpose": "支付钢材采购预付款", "repay_source": "贸易回款",
                "board_date": "2026-10-18", "handler": "刘某",
                "overview": "公司为区域性建材贸易商，毛利率较低，资金周转依赖银行短期借款。"},
        "guarantee": {"guarantor": "瑞丰实业集团有限公司", "amount": "3,000.00", "ga": "11,800.00",
                      "net_assets": "4,200.00", "date": "2026-10-20", "outstanding": "5,600.00"},
        "auth": {"date": "2026-10-19"},
        "docs": ["application", "license", "fs2024", "fs2025", "guarantee", "auth", "board"],
        "years": {
            2023: dict(rev="10500", cost_ratio="0.93", other_inc="10", other_exp="4", tax_rate="0.25", total_assets="9800",
                       debt_ratio="0.82", cur_asset_ratio="0.85", cur_liab_ratio="0.90", paid_in="2000", ocf="120", icf="-60", fcf="50", opex_ratio="0.05"),
            2024: dict(rev="11300", cost_ratio="0.93", other_inc="12", other_exp="5", tax_rate="0.25", total_assets="10600",
                       debt_ratio="0.85", cur_asset_ratio="0.86", cur_liab_ratio="0.90", paid_in="2000", ocf="-260", icf="-80", fcf="420", opex_ratio="0.05"),
            2025: dict(rev="12000", cost_ratio="0.935", other_inc="8", other_exp="6", tax_rate="0.25", total_assets="11500",
                       debt_ratio="0.88", cur_asset_ratio="0.87", cur_liab_ratio="0.91", paid_in="2000", ocf="-410", icf="-50", fcf="560", opex_ratio="0.05"),
        },
        "notes": {
            2024: ["主营业务：建材、钢材批发，前五大供应商合计占采购额 58.0%。",
                   "对外担保：为关联方瑞丰实业集团有限公司提供担保 1,800.00 万元。",
                   "重大诉讼：无。"],
            2025: ["主营业务：建材、钢材批发，预付款项余额较上年增长 35.0%。",
                   "关联交易：本年向关联方瑞丰实业集团有限公司销售钢材 2,640.00 万元，占营业收入 22.0%。",
                   "对外担保：为关联方瑞丰实业集团有限公司提供担保 2,500.00 万元。",
                   "前期差错更正：本年对上年末所有者权益进行追溯调整，具体调整事项未在附注中单独披露。",
                   "重大诉讼：无。"],
        },
        # 预埋缺陷：2025 报表「上年年末」所有者权益比 2024 报表期末少 50（跨期不衔接）
        "defects": [("fs2025", "prev", "所有者权益合计", "-50")],
    },
    "D_jiahe": {
        "name": "嘉禾农业发展有限公司", "short": "JH", "code": "91330183MA2J4N8T2E", "legal_rep": "孙某芳",
        "reg_capital": "1,000.00", "founded": "2017-03-31", "address": "浙江省杭州市某县某镇（脱敏）",
        "scope": "蔬菜、水果种植与销售；农产品初加工。",
        "license": {"term": "2017-03-31 至 2027-03-30"},
        "app": {"date": "2026-10-28", "amount": "500.00", "term_months": 24, "product": "流动资金贷款",
                "guarantee_type": "信用", "purpose": "购买种苗、化肥及支付季节性用工费用",
                "repay_source": "农产品销售回款", "board_date": "2026-10-20", "handler": "吴某",
                "overview": "公司以设施蔬菜种植为主，销售给本地商超和农批市场。"},
        "guarantee": None,
        "auth": {"date": "2026-03-15"},
        "docs": ["application", "license", "fs2025", "auth"],
        "years": {
            2024: dict(rev="1320", cost_ratio="0.72", other_inc="60", other_exp="8", tax_rate="0.00", total_assets="2600",
                       debt_ratio="0.48", cur_asset_ratio="0.40", cur_liab_ratio="0.75", paid_in="1000", ocf="140", icf="-90", fcf="-20"),
            2025: dict(rev="1400", cost_ratio="0.72", other_inc="75", other_exp="10", tax_rate="0.00", total_assets="2750",
                       debt_ratio="0.47", cur_asset_ratio="0.40", cur_liab_ratio="0.75", paid_in="1000", ocf="150", icf="-110", fcf="-15"),
        },
        "notes": {
            2025: ["主营业务：设施蔬菜种植，种植面积约 320 亩（脱敏）。",
                   "政府补助：本年收到农业产业化补助 70.00 万元，计入营业外收入。",
                   "税收优惠：农产品初级销售免征企业所得税。",
                   "对外担保：无。", "重大诉讼：无。"],
        },
        # 预埋缺陷：2025 年净利润比「利润总额-所得税」多 35（利润表不勾稽）
        "defects": [("fs2025", "cur", "净利润", "35")],
    },
}

DOC_FILES = {"application": "01_借款申请书", "license": "02_营业执照", "fs2024": "03_2024年度审计报告",
             "fs2025": "04_2025年度审计报告", "guarantee": "05_保证担保函", "auth": "06_征信授权书", "board": "07_股东会决议"}


def main():
    if OUT.exists():
        for p in OUT.iterdir():
            if p.is_dir():
                shutil.rmtree(p)
    OUT.mkdir(parents=True, exist_ok=True)
    manifest = {}
    for key, co in COMPANIES.items():
        d = OUT / key
        years = {y: build_year(**{k: D(v) if k not in () else v for k, v in spec.items()}) for y, spec in co["years"].items()}
        files = []
        for doc in co["docs"]:
            if doc == "application":
                pages = application_doc(co)
            elif doc == "license":
                pages = license_doc(co)
            elif doc.startswith("fs"):
                y = int(doc[2:])
                cur, prev = dict(years[y]), dict(years[y - 1])
                for (ddoc, col, field, delta) in co.get("defects", []):
                    if ddoc == doc:
                        tgt = cur if col == "cur" else prev
                        tgt[field] = q(tgt[field] + D(delta))
                pages = statement_doc(co, y, cur, prev, {"items": co["notes"][y]})
            elif doc == "guarantee":
                pages = guarantee_doc(co)
            elif doc == "auth":
                pages = auth_doc(co)
            elif doc == "board":
                pages = board_doc(co)
            write_doc(d, DOC_FILES[doc], pages)
            files.append(DOC_FILES[doc])
        sup_files = []
        if co.get("supplement"):
            sup = co["supplement"]
            sco = dict(co, guarantee=sup.get("guarantee"), auth=sup.get("auth"))
            for doc in sup["docs"]:
                if doc.startswith("fs"):
                    y = int(doc[2:])
                    pages = statement_doc(sco, y, dict(years[y]), dict(years[y - 1]), {"items": co["notes"][y]})
                    pages[0] = pages[0].replace("审计报告及财务报表", "审计报告及财务报表（更正版）")
                    fname = DOC_FILES[doc] + "_更正版"
                else:
                    pages = {"guarantee": guarantee_doc, "auth": auth_doc}[doc](sco)
                    fname = DOC_FILES[doc]
                write_doc(d / "supplement", fname, pages)
                sup_files.append(fname)
        app = co["app"]
        manifest[key] = {
            "supplement_files": sup_files,
            "company_name": co["name"], "credit_code": co["code"], "amount_wan": app["amount"].replace(",", ""),
            "term_months": app["term_months"], "product_type": app["product"], "guarantee_type": app["guarantee_type"],
            "apply_date": app["date"], "files": files,
            "source": "sample：脚本生成的脱敏模拟材料，非真实企业披露",
        }
    (OUT / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"generated {len(manifest)} sample companies -> {OUT}")


if __name__ == "__main__":
    main()
