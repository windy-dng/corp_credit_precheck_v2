"""构造规则/要件「变异测试」金标（运行一次后冻结为 data/eval/rule_mutations.json）。

方法：以材料齐全、勾稽全部通过的 A_huaheng（txt 源）为基线，对原文做定点篡改，
期望命中集合由会计恒等式人工推导（见每个模板的 expect），而不是用引擎跑出来再抄回去。
另设容差内扰动（±0.01）与合法修改作为对照组，用于测量误报。
"""
from __future__ import annotations

import json
import re
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASE = ROOT / "data" / "samples" / "A_huaheng" / "txt"
OUT = ROOT / "data" / "eval" / "rule_mutations.json"
D = Decimal


def fmt(x: Decimal) -> str:
    s = f"{abs(x):,.2f}"
    return f"({s})" if x < 0 else s


def parse(s: str) -> Decimal:
    neg = s.startswith("(")
    v = D(s.strip("()").replace(",", ""))
    return -v if neg else v


def row(text: str, field: str):
    m = re.search(rf"^\| {re.escape(field)} \| ([^|]+) \| ([^|]+) \|$", text, re.M)
    return m.group(0), m.group(1).strip(), m.group(2).strip()


FS = {2024: "03_2024年度审计报告", 2025: "04_2025年度审计报告"}

# 字段 → 本期列篡改应命中的 FIN 规则（同年度）
CUR_EXPECT = {
    "资产总计": ["FIN-001", "FIN-002"],
    "负债合计": ["FIN-001", "FIN-003"],
    # 2026-11-11 新增明细加总规则 FIN-008/009/010 后：合计行被篡改 → 「明细之和 ≠ 合计」同时命中
    "所有者权益合计": ["FIN-001", "FIN-010"],
    "流动资产合计": ["FIN-002", "FIN-008"],
    "非流动资产合计": ["FIN-002", "FIN-008"],
    "流动负债合计": ["FIN-003", "FIN-009"],
    "非流动负债合计": ["FIN-003", "FIN-009"],
    "净利润": ["FIN-004"],
    "利润总额": ["FIN-004", "FIN-005"],
    "所得税费用": ["FIN-004"],
    "营业利润": ["FIN-005"],
    "营业外收入": ["FIN-005"],
    "营业外支出": ["FIN-005"],
    "营业收入": [],               # 营收本身不参与恒等式；改 2024 本期会触发跨期不衔接
    "货币资金": ["FIN-008"],      # 明细科目：原为盲区（F-13），新增 FIN-008 后可检出
    "应付账款": ["FIN-009"],      # 明细负债科目
    "未分配利润": ["FIN-010"],    # 明细权益科目
}
CROSS = {"资产总计", "负债合计", "所有者权益合计", "营业收入", "净利润"}  # FIN-007 比对字段
DELTAS = ["0.02", "1.00", "-35.50", "120.00"]


def main():
    cases = []
    texts = {y: (BASE / f"{f}.txt").read_text(encoding="utf-8") for y, f in FS.items()}

    # 1) 本期列篡改
    for y, fname in FS.items():
        for field, exp in CUR_EXPECT.items():
            line, cur, prev = row(texts[y], field)
            for d in DELTAS:
                new = line.replace(f"| {cur} |", f"| {fmt(parse(cur) + D(d))} |", 1)
                expect = [f"{r}@{y}" for r in exp]
                if y == 2024 and field in CROSS:
                    expect.append("FIN-007@2024->2025")
                cases.append({"id": f"CUR-{y}-{field}-{d}", "kind": "rule", "edits": [[fname, line, new]],
                              "expect": sorted(expect)})
        # 容差内扰动（对照组，期望无命中）
        for field in ["资产总计", "净利润", "利润总额", "负债合计"]:
            line, cur, prev = row(texts[y], field)
            new = line.replace(f"| {cur} |", f"| {fmt(parse(cur) + D('0.01'))} |", 1)
            cases.append({"id": f"TOL-{y}-{field}", "kind": "rule", "edits": [[fname, line, new]], "expect": []})
        # 删除关键科目行
        for field in ["营业收入", "净利润", "资产总计", "经营活动产生的现金流量净额"]:
            line, _, _ = row(texts[y], field)
            exp = [f"FIN-006@{y}"]
            # 删掉恒等式里的科目后对应恒等式改为 skipped，不算命中
            cases.append({"id": f"DEL-{y}-{field}", "kind": "rule", "edits": [[fname, line + "\n", ""]], "expect": exp})

    # 2) 2025 年报「上期」列篡改 → 仅跨期不衔接
    for field in sorted(CROSS):
        line, cur, prev = row(texts[2025], field)
        for d in ["0.50", "-50.00"]:
            parts = line.split("|")
            parts[3] = f" {fmt(parse(prev) + D(d))} "
            exp = ["FIN-007@2024->2025"] + (["FIN-010@2025"] if field == "所有者权益合计" else [])
            cases.append({"id": f"PREV-2025-{field}-{d}", "kind": "rule", "edits": [[FS[2025], line, "|".join(parts)]],
                          "expect": sorted(exp)})

    # 3) 一致性类（CON）
    con = [
        ("CON-NAME-LIC", "02_营业执照", "名称：华衡精密机械有限公司", "名称：华衡精密机械股份有限公司", ["CON-001@application"]),
        ("CON-NAME-APP", "01_借款申请书", "申请人：华衡精密机械有限公司", "申请人：华衡精密机械（杭州）有限公司", ["CON-001@application"]),
        ("CON-NAME-CRA", "06_征信授权书", "授权人：华衡精密机械有限公司", "授权人：华衡机械有限公司", ["CON-001@application"]),
        ("CON-CODE-LIC", "02_营业执照", "统一社会信用代码：91330106MA2H8K3Q1A", "统一社会信用代码：91330106MA2H8K3Q1B", ["CON-002@application"]),
        ("CON-CODE-APP", "01_借款申请书", "统一社会信用代码：91330106MA2H8K3Q1A", "统一社会信用代码：91330106MA2H8K3Q7A", ["CON-002@application"]),
        ("CON-GUA-AMT", "05_保证担保函", "担保金额：1,500.00 万元", "担保金额：1,000.00 万元", ["CON-003@application"]),
        ("CON-GUA-DEBTOR", "05_保证担保函", "鉴于被担保人华衡精密机械有限公司", "鉴于被担保人华衡贸易有限公司", ["CON-003@application"]),
        ("CON-AMT-APP", "01_借款申请书", "申请金额：1,500.00 万元", "申请金额：1,600.00 万元", ["CON-005@application"]),
        ("CON-AMT-BRD", "07_股东会决议", "申请流动资金贷款 1,500.00 万元", "申请流动资金贷款 1,200.00 万元", ["CON-005@application"]),
        ("CON-TERM-SHORT", "02_营业执照", "营业期限：2012-06-18 至 长期", "营业期限：2012-06-18 至 2027-01-31", ["CON-004@application"]),
        ("CON-GUATYPE", "01_借款申请书", "担保方式：保证", "担保方式：抵押", ["CON-006@application"]),
        # 对照组：合法修改，不应命中
        ("CTRL-TERM-LONG", "02_营业执照", "营业期限：2012-06-18 至 长期", "营业期限：2012-06-18 至 2032-06-17", []),
        ("CTRL-GUA-MORE", "05_保证担保函", "担保金额：1,500.00 万元", "担保金额：1,800.00 万元", []),
        ("CTRL-PURPOSE", "01_借款申请书", "借款用途：采购数控机床原材料", "借款用途：采购数控系统及原材料", []),
    ]
    for cid, f, a, b, exp in con:
        cases.append({"id": cid, "kind": "rule", "edits": [[f, a, b]], "expect": exp})

    # 4) 要件清单类
    chk = [
        ("CHK-DROP-APP", {"drop": ["01_借款申请书"]}, ["DOC-APP:missing"]),
        ("CHK-DROP-LIC", {"drop": ["02_营业执照"]}, ["DOC-LIC:missing"]),
        ("CHK-DROP-FS2024", {"drop": ["03_2024年度审计报告"]}, ["DOC-FS-2024:missing"]),
        ("CHK-DROP-FS2025", {"drop": ["04_2025年度审计报告"]}, ["DOC-FS-2025:missing"]),
        ("CHK-DROP-GUA", {"drop": ["05_保证担保函"]}, ["DOC-GUA:missing"]),
        ("CHK-DROP-CRA", {"drop": ["06_征信授权书"]}, ["DOC-CRA:missing"]),
        ("CHK-DROP-BRD", {"drop": ["07_股东会决议"]}, ["DOC-BRD:missing"]),
        ("CHK-DROP-FS-BOTH", {"drop": ["03_2024年度审计报告", "04_2025年度审计报告"]}, ["DOC-FS-2024:missing", "DOC-FS-2025:missing"]),
        ("CHK-CRA-OLD", {"edits": [["06_征信授权书", "授权日期：2026-10-16", "授权日期：2026-05-01"]]}, ["DOC-CRA:invalid"]),
        ("CHK-CRA-FUTURE", {"edits": [["06_征信授权书", "授权日期：2026-10-16", "授权日期：2026-12-01"]]}, ["DOC-CRA:invalid"]),
        ("CHK-CRA-UNSIGNED", {"edits": [["06_征信授权书", "授权人签章：已签章", "授权人签章：未签章"]]}, ["DOC-CRA:invalid"]),
        ("CHK-BRD-UNSIGNED", {"edits": [["07_股东会决议", "全体股东签字：已签字", "全体股东签字：待签字"]]}, ["DOC-BRD:invalid"]),
        ("CHK-LIC-EXPIRED", {"edits": [["02_营业执照", "营业期限：2012-06-18 至 长期", "营业期限：2012-06-18 至 2026-09-30"]]}, ["DOC-LIC:invalid"]),
        # 对照：金额 <1000 万时股东会决议非必需；信用方式下担保函非必需
        ("CHK-CTRL-SMALL-AMT", {"app_patch": {"amount_wan": "900.00"}, "drop": ["07_股东会决议"],
                                "edits": [["01_借款申请书", "申请金额：1,500.00 万元", "申请金额：900.00 万元"],
                                          ["05_保证担保函", "担保金额：1,500.00 万元", "担保金额：900.00 万元"]]}, []),
        ("CHK-CTRL-CREDIT", {"app_patch": {"guarantee_type": "信用"}, "drop": ["05_保证担保函"]}, []),
        ("CHK-CRA-89D", {"edits": [["06_征信授权书", "授权日期：2026-10-16", "授权日期：2026-07-23"]]}, []),
    ]
    for cid, spec, exp in chk:
        cases.append({"id": cid, "kind": "checklist", **{"edits": [], "drop": []}, **spec, "expect": sorted(exp)})

    OUT.write_text(json.dumps({"_note": __doc__.strip(), "base": "A_huaheng/txt", "cases": cases},
                              ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{len(cases)} cases -> {OUT}")


if __name__ == "__main__":
    main()
