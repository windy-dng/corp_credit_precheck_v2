"""在真实年报节选（版面 TXT）上构造篡改用例 → data/eval/real_mutations.json（生成后冻结）。

做法与 build_mutations.py 相同：对原文数字做定点篡改，期望命中集合由会计恒等式人工推导（见 TEMPLATES），
不是用引擎跑出来再抄回去。为不破坏版面列位置，篡改后的数字保持右端对齐（左侧空格补齐/吸收）。
每家公司含：13 类可由恒等式推导的篡改 + 1 类已知盲区（营业收入单独篡改，不参与任何恒等式，预期无法检出）
+ 3 个对照组（容差内扰动、「其中」子项、非报表页数字），对照组期望零 FIN 命中。
"""
from __future__ import annotations

import json
import re
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REAL = ROOT / "data" / "real"
OUT = ROOT / "data" / "eval" / "real_mutations.json"
D = Decimal

# (case, 科目, 列, 期望命中规则, 说明)
TEMPLATES = [
    ("CASH", "货币资金", "cur", ["FIN-008"], "流动资产明细 → 流动资产合计"),
    ("CA_TOTAL", "流动资产合计", "cur", ["FIN-002", "FIN-008"], "合计行 → 资产总计恒等式 + 明细加总"),
    ("TA", "资产总计", "cur", ["FIN-001", "FIN-002"], "资产总计 → 两个恒等式"),
    ("AP", "应付账款", "cur", ["FIN-009"], "流动负债明细"),
    ("TL", "负债合计", "cur", ["FIN-001", "FIN-003"], "负债合计"),
    ("RE", "未分配利润", "cur", ["FIN-010"], "权益明细"),
    ("NI", "净利润", "cur", ["FIN-004"], "净利润 = 利润总额 − 所得税"),
    ("TAX", "所得税费用", "cur", ["FIN-004"], "所得税"),
    ("NOE", "营业外支出", "cur", ["FIN-005"], "利润总额 = 营业利润 + 营业外收支"),
    ("CF_TAX", "支付的各项税费", "cur", ["FIN-011"], "经营活动流出明细 → 流出小计"),
    ("CF_NET", "现金及现金等价物净增加额", "cur", ["FIN-011"], "净增加额 = 三项净额 + 汇率；期末 = 期初 + 净增加"),
    ("FA_PREV", "固定资产", "prev", ["FIN-008"], "上期列：非流动资产明细"),
    ("DEL_OCF", "经营活动产生的现金流量净额", "delete", ["FIN-006"], "删除关键科目行"),
    ("BLIND_REV", "营业收入", "cur", [], "已知盲区：营业收入不参与任何恒等式（真实利润表另有营业总成本等多层结构，本系统未建模）"),
]
NUM = re.compile(r"(?<!\S)(\(?-?\d{1,3}(?:,\d{3})+(?:\.\d+)?\)?|\(?-?\d+(?:\.\d+)?\)?)(?!\S)")


def fmt_like(old: str, v: Decimal) -> str:
    dec = len(old.split(".")[1]) if "." in old else 0
    s = f"{abs(v):,.{dec}f}"
    if old.startswith("("):
        return f"({s})" if v < 0 else s
    return ("-" + s) if v < 0 else s


def parse(old: str) -> Decimal:
    neg = old.startswith("(") or old.startswith("-")
    v = D(old.strip("()-").replace(",", ""))
    return -v if neg else v


def find_line(text: str, name: str, stmt_pages: set[int] | None = None):
    """在合并报表页里找某科目的行（名字归一后精确匹配）。返回 (行文本, 页号)。"""
    from src.materials.parser import normalize_item
    page = None
    for ln in text.splitlines():
        m = re.match(r"^=== 第(\d+)页 ===$", ln)
        if m:
            page = int(m.group(1))
            continue
        if stmt_pages and page not in stmt_pages:
            continue
        label = re.split(r"\s{2,}", ln.strip())[0] if ln.strip() else ""
        if label and normalize_item(label)[0] == name and NUM.search(ln[len(ln) - len(ln.lstrip()) + len(label):]):
            return ln, page
    return None, None


def mutate_line(ln: str, col: str, delta: Decimal) -> str:
    toks = [m for m in NUM.finditer(ln) if re.search(r"\d{3}", m.group(1))]
    if not toks:
        return ln
    m = toks[-2] if col == "cur" and len(toks) >= 2 else toks[-1] if col == "prev" else toks[-1] if len(toks) == 1 else toks[-2]
    old = m.group(1)
    new = fmt_like(old, parse(old) + delta)
    start, end = m.start(1), m.end(1)
    pad = len(new) - len(old)
    # 保持右端对齐：新串更长就吃掉左侧空格，更短就补空格
    left = ln[:start]
    if pad > 0:
        left = left[:-pad] if left.endswith(" " * (pad + 1)) else left
    elif pad < 0:
        left = left + " " * (-pad)
    return left + new + ln[end:]


def main():
    cases = []
    for d in sorted(REAL.iterdir()):
        if not (d / "meta.json").exists():
            continue
        meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
        text = (d / meta["excerpt_txt"]).read_text(encoding="utf-8")
        stmt_pages = {p for k in ("合并资产负债表", "合并利润表", "合并现金流量表") for p in meta["selected_pages"][k]}
        from src.materials.parser import parse_file
        unit_small = parse_file(d / meta["excerpt_txt"]).unit == "千元"   # 以合并报表表头的单位为准
        delta = D("12346") if unit_small else D("12345600.00")      # 千元报表 ≈ 1,234.6 万元；元报表 = 1,234.56 万元
        for cid, name, col, exp, why in TEMPLATES:
            ln, page = find_line(text, name, stmt_pages)
            if ln is None:
                continue
            new = "" if col == "delete" else mutate_line(ln, col, delta)
            a, b = (ln + "\n", "") if col == "delete" else (ln, new)
            cases.append({"id": f"{d.name}:{cid}", "company": d.name, "kind": "tamper", "edit": [a, b], "page": page,
                          "expect": sorted(f"{r}@{meta['year']}" for r in exp), "why": why,
                          "blind_spot": not exp})
        # 对照组
        ln, page = find_line(text, "货币资金", stmt_pages)
        if ln:
            has_dec = "." in NUM.findall(ln)[-1]
            tiny = D("0.50") if has_dec else D("1")   # 到分的报表 +0.50 元；取整报表 +1 个记账单位
            unit = "千元" if unit_small else "元"
            cases.append({"id": f"{d.name}:CTRL_TOL", "company": d.name, "kind": "control",
                          "edit": [ln, mutate_line(ln, "cur", tiny)], "page": page, "expect": [],
                          "why": f"容差内扰动（+{tiny} {unit}，不超过舍入容差）"})
        for sub in ("子公司吸收少数股东投资收到的现金", "子公司支付给少数股东的股利、利润", "应收股利", "应付股利"):
            ln, page = find_line(text, sub, stmt_pages)
            if ln:
                cases.append({"id": f"{d.name}:CTRL_SUB", "company": d.name, "kind": "control",
                              "edit": [ln, mutate_line(ln, "cur" if len(NUM.findall(ln)) >= 2 else "prev", delta)],
                              "page": page, "expect": [], "why": f"「其中」子项「{sub}」不计入小计，改动不应触发明细加总"})
                break
        other = [p for p in meta["selected_pages"].get("主要会计数据", [])]
        if other:
            blk = text.split(f"=== 第{other[0]}页 ===")[1].split("=== 第")[0]
            ln = next((l for l in blk.splitlines() if NUM.search(l) and "," in l), None)
            if ln:
                cases.append({"id": f"{d.name}:CTRL_NONSTMT", "company": d.name, "kind": "control",
                              "edit": [ln, mutate_line(ln, "cur", delta)], "page": other[0], "expect": [],
                              "why": "非报表页（主要会计数据摘要）数字改动，不进入报表勾稽"})
    OUT.write_text(json.dumps({"_note": __doc__.strip(), "cases": cases}, ensure_ascii=False, indent=1), encoding="utf-8")
    n_t = sum(c["kind"] == "tamper" for c in cases)
    print(f"{len(cases)} cases（篡改 {n_t}，对照 {len(cases) - n_t}）-> {OUT}")


if __name__ == "__main__":
    main()
