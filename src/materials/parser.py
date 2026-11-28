"""材料解析：PDF/TXT → 分页文本 → 文档类型识别 → 结构化字段抽取（金额统一 Decimal，单位万元）。

设计要点
- PDF 走 pypdf 真实解析；中文 PDF 抽取常出现「字间插空格」，在 normalize_pdf_text 中修复（见 FAILURE_CASES F-01）。
- 每个抽取字段都记录 (page, line) 溯源，规则命中时可直接回指证据。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path

PAGE_MARK = re.compile(r"^=== 第(\d+)页 ===$", re.M)


@dataclass
class Page:
    page: int
    text: str
    layout: str | None = None   # 版面保持文本（pypdf layout 模式），真实年报表格按列位置取数用


@dataclass
class FieldValue:
    value: object
    page: int
    line: str
    raw: str = ""       # 原表数字字符串（真实年报：原单位，如「113,900,461,797.94」）


@dataclass
class ParsedDoc:
    filename: str
    doc_type: str
    pages: list[Page]
    fields: dict[str, FieldValue] = field(default_factory=dict)
    # 财报专用：{"cur": {科目: FieldValue}, "prev": {...}}
    statement: dict[str, dict[str, FieldValue]] = field(default_factory=dict)
    year: int | None = None
    # 报表行（保序，含明细/小计/其中项），供「明细加总=合计」类规则使用
    rows: list[dict] = field(default_factory=list)
    unit: str = "万元"            # 原表单位
    precision_wan: object = None  # 原表最小记账单位折算成万元（用于舍入容差），None=按 0.01 万元


# ----------------------------------------------------------------- 文本读取
def normalize_pdf_text(text: str) -> str:
    """修复 CJK PDF 字间空格：真实空格在抽取结果中是 3 个空格，字间是 1 个空格。"""
    # 部分 CID 字体（如 TTC 子集化）的 ToUnicode 映射会让 pypdf 吐出 UTF-16 残留的 \x00
    text = text.replace("\x00", "")
    lines = []
    for line in text.splitlines():
        s = line.strip()
        singles = len(re.findall(r"(?<=\S) (?=\S)", s))
        if singles and singles >= max(3, len(s.replace(" ", "")) * 0.5):
            s = re.sub(r" {2,}", "\x00", s).replace(" ", "").replace("\x00", " ")
        lines.append(s)
    return "\n".join(lines)


def pages_from_text(raw: str) -> list[Page]:
    """txt 材料用「=== 第N页 ===」分页；无分页标记则整体视为第 1 页。"""
    parts = PAGE_MARK.split(raw)
    if len(parts) == 1:
        return [Page(1, raw.strip("\n"))]
    # 只去掉首尾空行、不去行首空格：真实年报版面文本靠列位置取数
    return [Page(int(parts[i]), parts[i + 1].strip("\n").rstrip()) for i in range(1, len(parts), 2)]


def read_pages(path: Path) -> list[Page]:
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        from pypdf import PdfReader

        reader = PdfReader(str(path))
        labels = list(reader.page_labels)
        out = []
        for i, p in enumerate(reader.pages):
            text = normalize_pdf_text(p.extract_text() or "")
            try:  # 版面模式：保留列位置，真实年报「附注/本期/上期」靠列对齐区分（F-17）
                layout = (p.extract_text(extraction_mode="layout") or "").replace("\x00", "")
            except Exception:  # pragma: no cover - 个别字体版面模式失败时退回普通文本
                layout = None
            # 节选 PDF 用页码标签记录原年报页码，证据可直接对应原文第几页
            no = int(labels[i]) if i < len(labels) and str(labels[i]).isdigit() else i + 1
            out.append(Page(no, text, layout))
        return out
    if suffix in {".txt", ".md"}:
        pages = pages_from_text(path.read_text(encoding="utf-8"))
        for pg in pages:
            pg.layout = pg.text
        return pages
    raise ValueError(f"不支持的材料格式：{suffix}（仅 pdf/txt/md）")


# ----------------------------------------------------------------- 类型识别
DOC_TYPES = {
    "loan_application": ["借款申请书", "贷款申请书"],
    "business_license": ["营业执照"],
    "financial_statement": ["审计报告", "资产负债表", "财务报表", "年度报告", "年年度报告"],
    "guarantee_letter": ["担保函", "保证合同"],
    "credit_authorization": ["征信查询授权书", "征信授权书"],
    "board_resolution": ["股东会决议", "董事会决议"],
}


def classify(filename: str, pages: list[Page]) -> str:
    head = filename + "\n" + (pages[0].text[:200] if pages else "")
    # 标题优先：取首页前几行
    for dt, kws in DOC_TYPES.items():
        if any(k in head for k in kws):
            return dt
    return "unknown"


# ----------------------------------------------------------------- 金额
NUM = r"\(?-?[\d,]+(?:\.\d+)?\)?"


def parse_amount(s: str) -> Decimal | None:
    s = s.strip().replace("，", ",").replace(" ", "")
    neg = s.startswith("(") and s.endswith(")") or s.startswith("（") and s.endswith("）")
    s = s.strip("()（）").replace(",", "")
    if s in {"", "-", "—"}:
        return None
    try:
        v = Decimal(s)
    except InvalidOperation:
        return None
    return -v if neg else v


# 科目别名 → 规范名（真实报表常见写法差异）
ALIASES = {
    "资产合计": "资产总计", "负债总计": "负债合计", "所有者权益（或股东权益）合计": "所有者权益合计",
    "股东权益合计": "所有者权益合计", "一、营业收入": "营业收入", "营业总收入": "营业收入",
    "三、利润总额": "利润总额", "四、净利润": "净利润", "二、营业利润": "营业利润",
    "负债和股东权益总计": "负债和所有者权益总计",
}

ROW = re.compile(rf"^\|\s*([^|]+?)\s*\|\s*({NUM}|-)\s*\|\s*({NUM}|-)\s*\|$")


# ----------------------------------------------------------------- 真实年报（版面文本）报表解析
# 上市公司年报的合并报表是「科目 [附注] 本期 上期」的版面表格，没有「|」分隔；单列为空时普通文本抽取
# 会把仅有的一个数字挤到左边，无法判断属于本期还是上期（F-17）。这里用版面模式下数字的右对齐列位置分列。
UNIT_RX = re.compile(r"单位[：:]\s*(?:人民币)?\s*(元|千元|万元|百万元|亿元)")
UNIT_TO_WAN = {"元": Decimal("0.0001"), "千元": Decimal("0.1"), "万元": Decimal(1), "百万元": Decimal(100), "亿元": Decimal(10000)}
TOKEN_RX = re.compile(r"(?<!\S)(\(?-?\d{1,3}(?:,\d{3})+(?:\.\d+)?\)?|\(?-?\d+(?:\.\d+)?\)?|[-—–])(?!\S)")
# 表头允许「1、合并资产负债表」式编号前缀（中联重科，F-20）
STMT_ON = re.compile(r"^(?:\d+[、.．]|[一二三四五六七八九十]+[、.．])?(合并)?(资产负债表|利润表|现金流量表)\s*([（(]续[）)]|（摘要）)?$")
STMT_OFF = re.compile(r"^(?:\d+[、.．]|[一二三四五六七八九十]+[、.．])?(母公司|公司)(资产负债表|利润表|现金流量表)|(所有者|股东)权益变动表")
ENUM_RX = re.compile(r"^(?:[一二三四五六七八九十]+[、.．]|[（(][一二三四五六七八九十\d]+[）)]|\d+[、.．]|加[：:]|减[：:]|其中[：:])")
HEADER_LABELS = {"项目", "资产", "负债及股东权益", "负债和股东权益", "负债和所有者权益", "负债及所有者权益"}
SUB_ITEMS = {"应收利息", "应收股利", "应付利息", "应付股利", "数据资源", "优先股", "永续债"}
REAL_ALIASES = {
    "股东权益合计": "所有者权益合计", "所有者权益(或股东权益)合计": "所有者权益合计",
    "归属于母公司股东权益合计": "归属于母公司所有者权益合计", "归属于母公司所有者权益(或股东权益)合计": "归属于母公司所有者权益合计",
    "负债和股东权益总计": "负债和所有者权益总计", "负债和所有者权益(或股东权益)总计": "负债和所有者权益总计",
    "实收资本(或股本)": "实收资本", "股本": "实收资本", "资产合计": "资产总计", "负债总计": "负债合计",
    "归属于母公司所有者的净利润": "归属于母公司股东的净利润",
}


def _stmt_kind(header: str) -> str:
    return "BS" if "资产负债表" in header else "IS" if "利润表" in header else "CF"


def normalize_item(raw: str) -> tuple[str, bool, int]:
    """科目名归一：去编号/加减前缀/「（损失以“-”号填列）」类括注。返回 (规范名, 是否「其中」子项, 符号)。"""
    s = re.sub(r"\s+", "", raw).replace("（", "(").replace("）", ")")
    sub = s.startswith("其中:") or s.startswith("其中：")
    sign = -1 if re.match(r"^减[:：]", s) else 1
    prev = None
    while prev != s:
        prev = s
        s = re.sub(r"^(?:[一二三四五六七八九十]+[、.．]|\([一二三四五六七八九十\d]+\)|\d+[、.．]|加[:：]|减[:：]|其中[:：])", "", s)
    s = re.sub(r"“[^”]*”", "", s)                 # 「（损失以“()”填列）」里的引号内容先去掉
    s = re.sub(r"\([^()]*(以|填列|或股|或所有)[^()]*\)", "", s)
    s = re.sub(r"\([^()]*(以|填列)[^()]*$", "", s)  # 跨行被截断的括注，如格力「归属于母公司股东的净利润(净亏损以号填」
    s = re.sub(r"\(亏损\)/?|\(损失\)/?|/?\(使用\)", "", s)   # 万科写法：营业(亏损)/利润、投资活动产生/(使用)的…
    m = re.match(r"^(经营|投资|筹资)活动(产生|使用)?的?现金流量净额$", s)
    if m:
        s = f"{m.group(1)}活动产生的现金流量净额"
    if re.match(r"^现金及现金等价物净(增加|减少|\(减少\)/增加|增加/\(减少\))额$", s):
        s = "现金及现金等价物净增加额"
    s = re.sub(r"^年初现金", "期初现金", re.sub(r"^年末现金", "期末现金", s))
    s = REAL_ALIASES.get(s, s)
    return s, sub or s in SUB_ITEMS, sign


def _column_edges(lines: list[str]) -> tuple[int, int] | None:
    """本页「本期/上期」两列数字的右边界：取同时有 ≥2 个金额 token 的行，最后两个 token 的结束位置众数。"""
    cur_ends, prev_ends = [], []
    for ln in lines:
        toks = [m for m in TOKEN_RX.finditer(ln) if re.search(r"\d", m.group(1))]
        money = [m for m in toks if ("," in m.group(1) or "." in m.group(1) or len(m.group(1).strip("()-")) >= 4)]
        if len(money) >= 2:
            cur_ends.append(money[-2].end())
            prev_ends.append(money[-1].end())
    if len(cur_ends) < 2:
        return None
    mode = lambda xs: max(set(xs), key=xs.count)
    return mode(cur_ends), mode(prev_ends)


def extract_layout_statement(pages: list[Page]) -> tuple[dict, list[dict], str, Decimal | None]:
    cur: dict[str, FieldValue] = {}
    prev: dict[str, FieldValue] = {}
    rows: list[dict] = []
    unit, precision = None, None
    active, kind = False, None
    for p in pages:
        text = p.layout or p.text
        lines = text.splitlines()
        # 同一页可能前半是上一张表的续页、后半是新表，两张表列位置不同 → 按表头分段各自求列边界
        seg_edges, seg, cuts = [], [], []
        for i, ln in enumerate(lines):
            h = re.sub(r"\s+", "", ln)
            if STMT_ON.match(h) or (STMT_OFF.search(h) and len(h) <= 20):
                cuts.append(i)
        bounds = [0] + cuts + [len(lines)]
        line_edges = [None] * len(lines)
        for a, b in zip(bounds, bounds[1:]):
            e = _column_edges(lines[a:b]) or _column_edges(lines)
            for i in range(a, b):
                line_edges[i] = e
        last_row = None
        for li, ln in enumerate(lines):
            edges = line_edges[li]
            # 版面模式偶尔把负号与数字拆开（宇通现金流量表「- 3,173,741,596.85」，F-18）；等长替换不影响列位置
            ln = re.sub(r"(?<!\S)([-−－])\s(?=\d)", r" \1", ln).replace("−", "-").replace("－", "-")
            st = ln.strip()
            um = UNIT_RX.search(st)
            if um and active:
                unit = um.group(1)
            head = re.sub(r"\s+", "", st)
            if STMT_OFF.search(head) and len(head) <= 20:
                active, last_row = False, None
                continue
            if STMT_ON.match(head):
                active, kind, last_row = True, _stmt_kind(head), None
                continue
            if not active or not st or edges is None:
                continue
            tol = 3
            assigned = {}
            first_tok = None
            for m in TOKEN_RX.finditer(ln):
                e = m.end()
                col = "cur" if abs(e - edges[0]) <= tol else "prev" if abs(e - edges[1]) <= tol else None
                if col and col not in assigned:
                    assigned[col] = m.group(1)
                    first_tok = m.start() if first_tok is None else min(first_tok, m.start())
            if len(assigned) < 2 and edges[1] - edges[0] >= 10:
                # 版面模式下「负债和所有者权益总计」这类长标签行的本期列数字右边界会偏移 4~6 个字符（宁德时代、立讯精密），
                # 超过 tol 被丢弃，从而缺「负债和所有者权益总计」字段。列距足够大时，按「离哪列更近 + 从左到右」宽容匹配。
                band = max(6, min(18, (edges[1] - edges[0]) // 3))
                money = [m for m in TOKEN_RX.finditer(ln) if re.search(r"\d", m.group(1))
                         and ("," in m.group(1) or "." in m.group(1) or len(m.group(1).strip("()-")) >= 4)]
                if len(money) >= 2:
                    mc, mp = money[-2], money[-1]
                    if abs(mc.end() - edges[0]) <= band and abs(mp.end() - edges[1]) <= band and mc.end() < mp.start():
                        for col, mm in (("cur", mc), ("prev", mp)):
                            if col not in assigned:
                                assigned[col] = mm.group(1)
                                first_tok = mm.start() if first_tok is None else min(first_tok, mm.start())
                elif len(money) == 1 and not assigned:
                    d0, d1 = abs(money[0].end() - edges[0]), abs(money[0].end() - edges[1])
                    if min(d0, d1) <= band and abs(d0 - d1) >= 4:
                        assigned["cur" if d0 < d1 else "prev"] = money[0].group(1)
                        first_tok = money[0].start()
            label_part = ln[:first_tok] if first_tok is not None else ln
            label = re.split(r"\s{2,}", label_part.strip())[0] if label_part.strip() else ""
            if not assigned:
                # 无数字行：要么是科目名换行的续行（缩进更浅、非编号开头），要么是空值科目/小节标题
                indent = len(ln) - len(ln.lstrip())
                if (last_row is not None and indent <= 1 and not st.endswith("：") and not ENUM_RX.match(st)
                        and len(st) <= 20 and not re.search(r"\d", st)):
                    last_row["raw_name"] += st
                    name, sub, sign = normalize_item(last_row["raw_name"])
                    _rename(last_row, name, sub, sign, cur, prev)
                last_row = None
                continue
            if not label or re.sub(r"\s", "", label) in HEADER_LABELS or all(re.fullmatch(r"20\d{2}", v) for v in assigned.values()):
                continue
            name, sub, sign = normalize_item(label)
            row = {"stmt": kind, "name": name, "raw_name": label, "sub": sub, "sign": sign, "page": p.page,
                   "line": " ".join(ln.split()), "cur": None, "prev": None, "cur_raw": "", "prev_raw": ""}
            for col in ("cur", "prev"):
                if col in assigned:
                    v = parse_amount(assigned[col])
                    row[col], row[col + "_raw"] = v, assigned[col]
            rows.append(row)
            last_row = row
            _register(row, cur, prev)
    factor = UNIT_TO_WAN.get(unit or "万元", Decimal(1))
    for r in rows:
        for col in ("cur", "prev"):
            if r[col] is not None:
                r[col] = r[col] * factor
    for d, col in ((cur, "cur"), (prev, "prev")):
        for k, fv in d.items():
            fv.value = fv.value * factor
    if unit:
        # 原表最小记账单位：元报表到分(0.01 元)，千元/万元报表到个位或分
        # 只看资产负债表金额行：利润表里的每股收益（0.7061 元/股）带小数，不能据此认定整张表记到分（F-22）
        money = [x for r in rows if r["stmt"] == "BS" for x in (r["cur_raw"], r["prev_raw"]) if x and len(x) >= 5]
        has_dec = bool(money) and sum("." in x for x in money) >= len(money) / 2
        precision = factor * (Decimal("0.01") if has_dec else Decimal(1))
    if "营业收入" not in cur and "营业总收入" in cur:   # 部分报表只列「营业总收入」
        cur["营业收入"] = cur["营业总收入"]
        if "营业总收入" in prev:
            prev["营业收入"] = prev["营业总收入"]
    return {"cur": cur, "prev": prev}, rows, unit or "万元", precision


def _register(row, cur, prev):
    # 「其中」子项也登记（如格力「其中：营业收入」），同名先到先得，不覆盖主科目
    for col, d in (("cur", cur), ("prev", prev)):
        if row[col] is not None and row["name"] not in d:
            d[row["name"]] = FieldValue(row[col], row["page"], row["line"], row[col + "_raw"])
            row.setdefault("_reg", []).append(col)


def _rename(row, name, sub, sign, cur, prev):
    old = row["name"]
    for col, d in (("cur", cur), ("prev", prev)):
        if col in row.get("_reg", []) and old in d:
            fv = d.pop(old)
            if name not in d:
                d[name] = fv
    row.update(name=name, sub=sub, sign=sign)


def _kv(pages: list[Page], key: str, pattern: str = r"(.+)") -> FieldValue | None:
    rx = re.compile(rf"{re.escape(key)}[：:]\s*{pattern}")
    for p in pages:
        for line in p.text.splitlines():
            m = rx.search(line)
            if m:
                return FieldValue(m.group(1).strip(), p.page, line.strip())
    return None


def _search(pages: list[Page], regex: str, amount: bool = False) -> FieldValue | None:
    rx = re.compile(regex)
    for p in pages:
        for line in p.text.splitlines():
            m = rx.search(line)
            if m:
                v = parse_amount(m.group(1)) if amount else m.group(1).strip()
                return FieldValue(v, p.page, line.strip())
    return None


def _amount_kv(pages, key) -> FieldValue | None:
    fv = _kv(pages, key, rf"({NUM})\s*万元")
    if fv:
        fv.value = parse_amount(fv.value)
    return fv


def extract(filename: str, pages: list[Page], doc_type: str | None = None) -> ParsedDoc:
    dt = doc_type or classify(filename, pages)
    doc = ParsedDoc(filename=filename, doc_type=dt, pages=pages)
    f = doc.fields
    def put(name, fv):
        if fv is not None:
            f[name] = fv

    if dt == "business_license":
        put("company_name", _kv(pages, "名称"))
        put("credit_code", _kv(pages, "统一社会信用代码", r"([0-9A-Z]{18})"))
        put("legal_rep", _kv(pages, "法定代表人"))
        put("term", _kv(pages, "营业期限"))
        put("founded", _kv(pages, "成立日期", r"(\d{4}-\d{2}-\d{2})"))
    elif dt == "loan_application":
        put("company_name", _kv(pages, "申请人"))
        put("credit_code", _kv(pages, "统一社会信用代码", r"([0-9A-Z]{18})"))
        put("amount", _amount_kv(pages, "申请金额"))
        put("term_months", _kv(pages, "借款期限", r"(\d+)\s*个月"))
        put("guarantee_type", _kv(pages, "担保方式"))
        put("apply_date", _kv(pages, "申请日期", r"(\d{4}-\d{2}-\d{2})"))
        put("purpose", _kv(pages, "借款用途"))
    elif dt == "guarantee_letter":
        put("guarantor", _search(pages, r"保证人[：:]?\s*(\S+?有限公司)自愿"))
        put("debtor", _search(pages, r"被担保人[：:]?\s*(\S+?有限公司)"))
        put("amount", _amount_kv(pages, "担保金额"))
        put("net_assets", _search(pages, rf"净资产[：:]?\s*({NUM})\s*万元", amount=True))
        put("outstanding", _amount_kv(pages, "保证人对外担保余额"))
    elif dt == "credit_authorization":
        put("company_name", _kv(pages, "授权人"))
        put("auth_date", _kv(pages, "授权日期", r"(\d{4}-\d{2}-\d{2})"))
        put("signed", _kv(pages, "授权人签章"))
    elif dt == "board_resolution":
        put("company_name", _kv(pages, "公司名称"))
        put("amount", _search(pages, rf"贷款\s*({NUM})\s*万元", amount=True))
        put("signed", _kv(pages, "全体股东签字"))
    elif dt == "financial_statement":
        y = _kv(pages, "报表日期", r"(\d{4})-12-31") or re.search(r"(\d{4})\s*年度", pages[0].text if pages else "")
        if isinstance(y, FieldValue):
            doc.year = int(y.value)
        elif y:
            doc.year = int(y.group(1))
        put("company_name", _kv(pages, "编制单位", r"(\S+)"))
        cur, prev = {}, {}
        rows, kind = [], None
        for p in pages:
            for line in p.text.splitlines():
                head = line.strip()
                if STMT_ON.match(re.sub(r"\s+", "", head)):
                    kind = _stmt_kind(head)
                m = ROW.match(line.strip())
                if not m or m.group(1) == "项目":
                    continue
                name = ALIASES.get(m.group(1), m.group(1))
                c, pv = parse_amount(m.group(2)), parse_amount(m.group(3))
                nm, sub, sign = normalize_item(name)
                rows.append({"stmt": kind, "name": name, "raw_name": m.group(1), "sub": sub, "sign": sign,
                             "page": p.page, "line": line.strip(), "cur": c, "prev": pv,
                             "cur_raw": m.group(2), "prev_raw": m.group(3)})
                if c is not None and name not in cur:
                    cur[name] = FieldValue(c, p.page, line.strip())
                if pv is not None and name not in prev:
                    prev[name] = FieldValue(pv, p.page, line.strip())
        doc.statement = {"cur": cur, "prev": prev}
        doc.rows = rows
        if not cur:
            # 不是「| 科目 | 本期 | 上期 |」格式 → 按真实年报版面表格解析
            doc.statement, doc.rows, doc.unit, doc.precision_wan = extract_layout_statement(pages)
            if doc.year is None:
                m = None
                for p in pages:
                    m = re.search(r"(20\d{2})\s*年\s*年?度报告", p.text)
                    if m:
                        break
                if m:
                    doc.year = int(m.group(1))
                else:  # 海螺水泥等年报页眉不写「年度报告」→ 取报表表头日期「2024年12月31日」（F-21）
                    for p in pages:
                        m = re.search(r"(20\d{2})年12月31日", re.sub(r"\s+", "", p.text))
                        if m and re.search(r"资产负债表", p.text):
                            doc.year = int(m.group(1))
                            break
            if "company_name" not in f:
                put("company_name", _search(pages, r"编制单位[：:]\s*(\S+?公司)"))
        if doc.year is not None:
            f["year"] = FieldValue(doc.year, pages[0].page if pages else 1, "")
    return doc


def parse_file(path: Path, doc_type: str | None = None) -> ParsedDoc:
    pages = read_pages(path)
    return extract(path.name, pages, doc_type)
