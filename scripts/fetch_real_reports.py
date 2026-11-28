"""下载真实上市公司年报（巨潮资讯网公开 PDF），自动定位并抽取「节选」页，生成 data/real/<slug>/。

用法：python scripts/fetch_real_reports.py            # 已下载则跳过下载，只重建节选
     python scripts/fetch_real_reports.py --check     # 只校验 sha256

产物（每家公司）：
  original/report.pdf   巨潮原始年报（体积大，不进压缩包，可用本脚本重新下载并按 sha256 校验）
  excerpt.pdf           节选页（pypdf 拷贝原页面，页码标签 = 原年报 PDF 页码，证据页码可直接回查原文）
  excerpt.txt           节选页的版面文本（=== 第N页 === 分页，N 为原年报 PDF 页码），供 TXT 链路/人工核对
  meta.json             来源、sha256、选页结果
边界：上市公司年报是公开披露信息，不是贷款申请材料；本项目只用它验证「报表解析 + 勾稽规则 + 问答」在真实版式上的表现。
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
import urllib.request
from pathlib import Path

from pypdf import PdfReader, PdfWriter

ROOT = Path(__file__).resolve().parent.parent
REAL = ROOT / "data" / "real"
UA = {"User-Agent": "Mozilla/5.0"}

# role: dev = 解析器开发时看过的 4 家；validation = 解析器定型后才下载、从未用于调试的 2 家（测真实误报用）
COMPANIES = [
    {"slug": "gree_000651", "name": "珠海格力电器股份有限公司", "short": "格力电器", "code": "000651", "year": 2024,
     "url": "https://static.cninfo.com.cn/finalpage/2025-04-28/1223330631.PDF", "role": "dev",
     "sha256": "c7184706caf5f57c04a795990967cfc4f4253024e02f8bdaffe2b260df2c6006"},
    {"slug": "sany_600031", "name": "三一重工股份有限公司", "short": "三一重工", "code": "600031", "year": 2024,
     "url": "https://static.cninfo.com.cn/finalpage/2025-04-18/1223129214.PDF", "role": "dev",
     "sha256": "09b21df2cef24fd85b4efa625579138241ae1de4fa7ad4f2c9fcef0c694a0d1a"},
    {"slug": "vanke_000002", "name": "万科企业股份有限公司", "short": "万科A", "code": "000002", "year": 2024,
     "url": "https://static.cninfo.com.cn/finalpage/2025-04-01/1222974139.PDF", "role": "dev",
     "sha256": "734370d32036c1a18716e42f2e96c0f6ffd8a48c1fe115ecda945a09eb416ac0"},
    {"slug": "yutong_600066", "name": "宇通客车股份有限公司", "short": "宇通客车", "code": "600066", "year": 2024,
     "url": "https://static.cninfo.com.cn/finalpage/2025-04-01/1222974533.PDF", "role": "dev",
     "sha256": "5edfe6e4ac095d6c28e17903cc87e284b5d8f75ba3be3f4515a0fbb92f5bc023"},
    {"slug": "conch_600585", "name": "安徽海螺水泥股份有限公司", "short": "海螺水泥", "code": "600585", "year": 2024,
     "url": "https://static.cninfo.com.cn/finalpage/2025-03-25/1222882790.PDF", "role": "validation", "sha256": None},
    {"slug": "zoomlion_000157", "name": "中联重科股份有限公司", "short": "中联重科", "code": "000157", "year": 2024,
     "url": "https://static.cninfo.com.cn/finalpage/2025-03-25/1222882571.PDF", "role": "validation", "sha256": None},
    # holdout_pool：只入库，不用于调参或评测；留给后续在未见面公司上的独立留出集
    {"slug": "hengrui_600276", "name": "江苏恒瑞医药股份有限公司", "short": "恒瑞医药", "code": "600276", "year": 2024,
     "url": "https://static.cninfo.com.cn/finalpage/2025-03-31/1222961962.PDF", "role": "holdout_pool", "sha256": None,
     "industry": "医药"},
    {"slug": "yili_600887", "name": "内蒙古伊利实业集团股份有限公司", "short": "伊利股份", "code": "600887", "year": 2024,
     "url": "https://static.cninfo.com.cn/finalpage/2025-04-30/1223421123.PDF", "role": "holdout_pool", "sha256": None,
     "industry": "食品饮料"},
    {"slug": "hikvision_002415", "name": "杭州海康威视数字技术股份有限公司", "short": "海康威视", "code": "002415", "year": 2024,
     "url": "https://static.cninfo.com.cn/finalpage/2025-04-19/1223153152.PDF", "role": "holdout_pool", "sha256": None,
     "industry": "电子/安防"},
    {"slug": "cyg_600900", "name": "中国长江电力股份有限公司", "short": "长江电力", "code": "600900", "year": 2024,
     "url": "https://static.cninfo.com.cn/finalpage/2025-04-30/1223421172.PDF", "role": "holdout_pool", "sha256": None,
     "industry": "电力公用事业"},
    {"slug": "zhongmian_601888", "name": "中国旅游集团中免股份有限公司", "short": "中国中免", "code": "601888", "year": 2024,
     "url": "https://static.cninfo.com.cn/finalpage/2025-03-29/1222944381.PDF", "role": "holdout_pool", "sha256": None,
     "industry": "零售（免税）"},
    {"slug": "wanhua_600309", "name": "万华化学集团股份有限公司", "short": "万华化学", "code": "600309", "year": 2024,
     "url": "https://static.cninfo.com.cn/finalpage/2025-04-15/1223097325.PDF", "role": "holdout_pool", "sha256": None,
     "industry": "化工"},
    {"slug": "catl_300750", "name": "宁德时代新能源科技股份有限公司", "short": "宁德时代", "code": "300750", "year": 2024,
     "url": "https://static.cninfo.com.cn/finalpage/2025-03-15/1222806982.PDF", "role": "holdout_pool", "sha256": None,
     "industry": "新能源/电池"},
    {"slug": "shunfeng_002352", "name": "顺丰控股股份有限公司", "short": "顺丰控股", "code": "002352", "year": 2024,
     "url": "https://static.cninfo.com.cn/finalpage/2025-03-29/1222943385.PDF", "role": "holdout_pool", "sha256": None,
     "industry": "物流运输"},
    # 第 9 轮第三批（holdout_pool，只入库）：避开已有 14 家和 holdout7/8 里出现过的「其他公司」
    {"slug": "haitian_603288", "name": "佛山市海天调味食品股份有限公司", "short": "海天味业", "code": "603288", "year": 2024,
     "url": "https://static.cninfo.com.cn/finalpage/2025-04-03/1222994233.PDF", "role": "holdout_pool", "sha256": None,
     "industry": "调味品"},
    {"slug": "crrc_601766", "name": "中国中车股份有限公司", "short": "中国中车", "code": "601766", "year": 2024,
     "url": "https://static.cninfo.com.cn/finalpage/2025-03-29/1222949477.PDF", "role": "holdout_pool", "sha256": None,
     "industry": "轨道交通装备"},
    {"slug": "longi_601012", "name": "隆基绿能科技股份有限公司", "short": "隆基绿能", "code": "601012", "year": 2024,
     "url": "https://static.cninfo.com.cn/finalpage/2025-05-07/1223477802.PDF", "role": "holdout_pool", "sha256": None,
     "industry": "光伏"},
    {"slug": "muyuan_002714", "name": "牧原食品股份有限公司", "short": "牧原股份", "code": "002714", "year": 2024,
     "url": "https://static.cninfo.com.cn/finalpage/2025-03-20/1222845025.PDF", "role": "holdout_pool", "sha256": None,
     "industry": "生猪养殖"},
    {"slug": "luxshare_002475", "name": "立讯精密工业股份有限公司", "short": "立讯精密", "code": "002475", "year": 2024,
     "url": "https://static.cninfo.com.cn/finalpage/2025-04-26/1223326862.PDF", "role": "holdout_pool", "sha256": None,
     "industry": "消费电子制造"},
    {"slug": "mindray_300760", "name": "深圳迈瑞生物医疗电子股份有限公司", "short": "迈瑞医疗", "code": "300760", "year": 2024,
     "url": "https://static.cninfo.com.cn/finalpage/2025-04-29/1223371173.PDF", "role": "holdout_pool", "sha256": None,
     "industry": "医疗器械"},
]

NUM_PREFIX = r"^(?:\d+[、.．]|[一二三四五六七八九十]+[、.．])?"
# 部分年报表头是「2024年12月31日合并资产负债表」或「2024年度合并及公司利润表」
DATE_PREFIX = r"(?:\d{4}年度|\d{4}年(?:\d{1,2}月\d{1,2}日)?)?"
ENTITY_PREFIX = r"(?:合并及(?:母公司|公司)|合并|母公司|公司)?"
STMT_NAME = r"(资产负债表|利润表|现金流量表|所有者权益变动表|股东权益变动表)"
CONT_SUFFIX = r"(?:[（(]续[）)])?"
STMT_ANY = re.compile(NUM_PREFIX + DATE_PREFIX + ENTITY_PREFIX + STMT_NAME + CONT_SUFFIX + r"$")


def _normalize_stmt_head(h: str) -> str:
    """去掉序号、日期、'合并及公司' 和 '（续）'，得到 '合并资产负债表' 这类规范表名。"""
    h = re.sub(NUM_PREFIX, "", h)
    h = re.sub(r"^(?:\d{4}年度|\d{4}年(?:\d{1,2}月\d{1,2}日)?)", "", h)
    h = re.sub(r"^合并及(?:母公司|公司)", "合并", h)
    h = re.sub(r"[（(]续[）)]$", "", h)
    return h


def sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def download(c: dict) -> Path:
    out = REAL / c["slug"] / "original" / "report.pdf"
    out.parent.mkdir(parents=True, exist_ok=True)
    if not out.exists():
        req = urllib.request.Request(c["url"], headers=UA)
        out.write_bytes(urllib.request.urlopen(req, timeout=300).read())
    got = sha256(out)
    if c["sha256"] and got != c["sha256"]:
        raise SystemExit(f"{c['slug']} sha256 不一致：{got}")
    return out


def _heads(text: str) -> list[tuple[int, str]]:
    out = []
    for i, ln in enumerate(text.splitlines()):
        h = re.sub(r"\s+", "", ln)
        # 日期前缀 +「（续）」会超过原 20 字上限，但仍是表头而非附注长句
        if len(h) <= 36 and STMT_ANY.match(h):
            out.append((i, _normalize_stmt_head(h)))
    return out


def select_pages(texts: list[str]) -> dict[str, list[int]]:
    """按关键词自动定位节选页（1 起页码）。"""
    n = len(texts)
    first = lambda pred, lo=0, hi=n: next((i + 1 for i in range(lo, hi) if pred(texts[i])), None)
    sel: dict[str, list[int]] = {}
    p = first(lambda t: "法定代表人" in t and ("公司信息" in t or "基本信息" in t or "中文名称" in t), 0, 20)
    sel["公司信息"] = [p] if p else []
    p = first(lambda t: "主要会计数据" in t and ("营业收入" in t), 0, 30)
    sel["主要会计数据"] = [p] + ([p + 1] if p and "总资产" not in texts[p - 1] and "资产总额" not in texts[p - 1] else []) if p else []
    p = first(lambda t: "前五名客户" in t, 0, 80)
    sel["前五名客户"] = [p] if p else []
    p = first(lambda t: re.search(r"[、.）)]\s*重大诉讼、仲裁事项", t) is not None, 20, n)
    sel["重大诉讼"] = [p] if p else []
    p = first(lambda t: re.search(r"公司(及其子公司)?对外担保情况|本集团对外担保", t) is not None, 20, n)
    sel["对外担保"] = [p, p + 1] if p else []
    p = first(lambda t: "审计意见" in t and "我们审计了" in t, 30, n)
    sel["审计报告"] = [p] if p else []
    for key, word in (("合并资产负债表", "资产负债表"), ("合并利润表", "利润表"), ("合并现金流量表", "现金流量表")):
        start = first(lambda t: any(h.startswith("合并" + word) for _, h in _heads(t)), 30, n)
        pages = []
        if start:
            pages.append(start)
            q = start + 1
            while q <= n:
                hs = _heads(texts[q - 1])
                other = [h for _, h in hs if not h.startswith("合并" + word)]
                if other:
                    # 下一张表的表头若不在页首，说明本表续到了这一页上半部分
                    idx = next(i for i, h in hs if not h.startswith("合并" + word))
                    nonblank = [l for l in texts[q - 1].splitlines()[:idx] if re.search(r"\d{2,}", l)]
                    if len(nonblank) > 3:
                        pages.append(q)
                    break
                pages.append(q)
                q += 1
                if len(pages) >= 4:
                    break
        sel[key] = pages
    return sel


def build(c: dict) -> dict:
    src = download(c)
    reader = PdfReader(str(src))
    texts = [(pg.extract_text() or "") for pg in reader.pages]
    sel = select_pages(texts)
    pages = sorted({p for v in sel.values() for p in v if p})
    w = PdfWriter()
    for p in pages:
        w.add_page(reader.pages[p - 1])
    for i, p in enumerate(pages):
        w.set_page_label(i, i, style="/D", start=p)
    d = REAL / c["slug"]
    title = f"{c['short']}{c['year']}年年度报告_节选"
    pdf_out = d / f"{title}.pdf"
    with open(pdf_out, "wb") as fh:
        w.write(fh)
    txt = []
    for p in pages:
        lay = reader.pages[p - 1].extract_text(extraction_mode="layout") or ""
        txt.append(f"=== 第{p}页 ===\n{lay.rstrip()}\n")
    (d / f"{title}.txt").write_text("\n".join(txt), encoding="utf-8")
    meta = {**{k: c[k] for k in ("slug", "name", "short", "code", "year", "url", "role")},
            "sha256_original": sha256(src), "original_pages": len(texts), "selected_pages": sel,
            "excerpt_pdf": pdf_out.name, "sha256_excerpt_pdf": sha256(pdf_out), "excerpt_txt": f"{title}.txt"}
    (d / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    return meta


def main(only: set[str] | None = None):
    metas = []
    for c in COMPANIES:
        if only and c["slug"] not in only:
            mp = REAL / c["slug"] / "meta.json"
            if not mp.exists():
                raise SystemExit(f"缺少已有 meta：{mp}（不要用 --only 跳过未入库的公司）")
            metas.append(json.loads(mp.read_text(encoding="utf-8")))
        else:
            metas.append(build(c))
    lines = ["# 真实年报数据来源（SOURCES）", "",
             "全部为上市公司在巨潮资讯网（证监会指定信息披露网站）公开披露的 2024 年年度报告原文 PDF。",
             "**边界**：年报是公开披露信息，不是贷款申请材料；要件清单、担保函、征信授权书等仍只能用模拟样例。",
             "这里只用来验证「报表解析 + 勾稽规则 + 材料问答」在真实版式上的表现。", "",
             "`role=dev`：解析器开发/修复时看过的 4 家；`role=validation`：解析器定型后才下载、未用于调试的 2 家，用来测真实误报；`role=holdout_pool`：只入库、未用于调参或评测，留给后续在未见面公司上的独立留出集。", "",
             "| 公司 | 代码 | 年度 | role | 原文 URL | 原文 sha256 | 原文页数 | 节选页（原 PDF 页码） |", "|---|---|---|---|---|---|---|---|"]
    for m in metas:
        sel = "；".join(f"{k} {','.join(map(str, v))}" for k, v in m["selected_pages"].items() if v)
        lines.append(f"| {m['name']} | {m['code']} | {m['year']} | {m['role']} | {m['url']} | `{m['sha256_original']}` | {m['original_pages']} | {sel} |")
    lines += ["", "节选 PDF 由 `scripts/fetch_real_reports.py` 用 pypdf 原样拷贝选中页面生成（未改动任何数字），页码标签设为原 PDF 页码；",
              "原始年报放在 `data/real/<slug>/original/report.pdf`（不进压缩包，运行脚本可重新下载并校验 sha256）。", ""]
    (REAL / "SOURCES.md").write_text("\n".join(lines), encoding="utf-8")
    for m in metas:
        print(m["slug"], m["selected_pages"])


if __name__ == "__main__":
    if "--check" in sys.argv:
        for c in COMPANIES:
            p = REAL / c["slug"] / "original" / "report.pdf"
            print(c["slug"], sha256(p) if p.exists() else "MISSING")
    else:
        only = None
        if "--only" in sys.argv:
            i = sys.argv.index("--only")
            if i + 1 >= len(sys.argv) or sys.argv[i + 1].startswith("-"):
                raise SystemExit("用法：--only slug,slug")
            only = {s.strip() for s in sys.argv[i + 1].split(",") if s.strip()}
            known = {c["slug"] for c in COMPANIES}
            unknown = only - known
            if unknown:
                raise SystemExit(f"未知 slug：{sorted(unknown)}")
        main(only)
