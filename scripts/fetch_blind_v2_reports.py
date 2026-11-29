"""准备 Week 4 冻结盲测使用的六家上市公司 2024 年报节选。"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from pypdf import PdfReader, PdfWriter

ROOT = Path(__file__).resolve().parents[1]
if not __package__:
    sys.path.insert(0, str(ROOT))

from scripts.fetch_real_reports import select_pages, sha256  # noqa: E402

BLIND = ROOT / "data" / "real_blind_v2"
CNINFO = "https://www.cninfo.com.cn"
STATIC_CNINFO = "https://static.cninfo.com.cn"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Referer": f"{CNINFO}/",
}

BLIND_COMPANIES = [
    {"slug": "byd_002594", "name": "比亚迪股份有限公司", "short": "比亚迪", "code": "002594", "year": 2024, "industry": "汽车制造", "column": "szse"},
    {"slug": "naura_002371", "name": "北方华创科技集团股份有限公司", "short": "北方华创", "code": "002371", "year": 2024, "industry": "半导体设备", "column": "szse"},
    {"slug": "zijin_601899", "name": "紫金矿业集团股份有限公司", "short": "紫金矿业", "code": "601899", "year": 2024, "industry": "有色金属采选冶", "column": "sse"},
    {"slug": "shenhua_601088", "name": "中国神华能源股份有限公司", "short": "中国神华", "code": "601088", "year": 2024, "industry": "煤炭与综合能源", "column": "sse"},
    {"slug": "zte_000063", "name": "中兴通讯股份有限公司", "short": "中兴通讯", "code": "000063", "year": 2024, "industry": "通信设备制造", "column": "szse"},
    {"slug": "wuliangye_000858", "name": "宜宾五粮液股份有限公司", "short": "五粮液", "code": "000858", "year": 2024, "industry": "食品饮料/白酒", "column": "szse"},
]

EXCLUDED_TITLES = (
    "摘要", "英文", "english", "h股", "更正公告", "取消", "提示性", "补充公告",
    "社会责任", "esg", "可持续发展", "审计报告", "财务报告", "内部控制",
)


def select_cninfo_announcement(announcements: list[dict], year: int = 2024) -> dict | None:
    full_report_titles = (f"{year}年年度报告", f"{year}年度报告", f"{year}年年报")
    matches = []
    for announcement in announcements:
        url = announcement.get("adjunctUrl") or ""
        title = (announcement.get("announcementTitle") or "").strip().casefold()
        if (url.lower().endswith(".pdf")
                and any(text in title for text in full_report_titles)
                and not any(text in title for text in EXCLUDED_TITLES)):
            matches.append(announcement)
    return max(matches, key=lambda item: int(item.get("announcementTime") or 0), default=None)


def _post_cninfo(path: str, form: dict[str, str]) -> list | dict:
    request = Request(f"{CNINFO}{path}", data=urlencode(form).encode("ascii"), headers=HEADERS, method="POST")
    with urlopen(request, timeout=30) as response:
        return json.load(response)


def resolve_cninfo_pdf_url(code: str, column: str, year: int = 2024) -> tuple[str, str]:
    companies = _post_cninfo("/new/information/topSearch/query", {"keyWord": code, "maxNum": "10"})
    org_id = next((item["orgId"] for item in companies if item.get("code") == code and item.get("orgId")), None)
    if org_id is None:
        raise ValueError(f"{code} 未找到巨潮资讯 orgId")

    filing_year = year + 1
    result = _post_cninfo("/new/hisAnnouncement/query", {
        "stock": f"{code},{org_id}",
        "tabName": "fulltext",
        "pageSize": "30",
        "pageNum": "1",
        "column": column,
        "category": "category_ndbg_szsh",
        "plate": "",
        "seDate": f"{filing_year}-01-01~{filing_year}-07-01",
        "isHLtitle": "false",
    })
    announcement = select_cninfo_announcement(result.get("announcements") or [], year)
    if announcement is None:
        raise ValueError(f"{code} 未找到 {year} 年度报告全文 PDF")
    return f"{STATIC_CNINFO}/{announcement['adjunctUrl'].lstrip('/')}", announcement["announcementTitle"].strip()


def _read_meta(company_dir: Path) -> dict | None:
    path = company_dir / "meta.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def _download_pdf(url: str, destination: Path, expected: str | None = None) -> str:
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as tmp:
        incoming = Path(tmp) / destination.name
        request = Request(url, headers=HEADERS)
        with urlopen(request, timeout=300) as response, incoming.open("wb") as output:
            shutil.copyfileobj(response, output)
        digest = sha256(incoming)
        if expected is not None and digest != expected:
            raise ValueError(f"{destination} SHA-256 不一致（预期 {expected}，实际 {digest}）")
        incoming.replace(destination)
    return digest


def _prepare_report(company: dict) -> dict:
    company_dir = BLIND / company["slug"]
    original = company_dir / "original" / "report.pdf"
    previous = _read_meta(company_dir)
    if previous is None:
        url, announcement_title = resolve_cninfo_pdf_url(company["code"], company["column"], company["year"])
        digest = _download_pdf(url, original)
    else:
        url, announcement_title = previous["url"], previous["announcement_title"]
        expected = previous["sha256_original"]
        digest = sha256(original) if original.is_file() else _download_pdf(url, original, expected)
        if digest != expected:
            raise ValueError(f"{original} SHA-256 不一致（预期 {expected}，实际 {digest}）")

    reader = PdfReader(original)
    texts = [page.extract_text() or "" for page in reader.pages]
    selected = {
        section: [number for number in numbers if 1 <= number <= len(texts)]
        for section, numbers in select_pages(texts).items()
    }
    pages = sorted({number for numbers in selected.values() for number in numbers})
    if not pages:
        raise ValueError(f"{company['slug']} 未定位到任何年报节选页")

    writer = PdfWriter()
    text_blocks = []
    for index, number in enumerate(pages):
        page = reader.pages[number - 1]
        writer.add_page(page)
        writer.set_page_label(index, index, style="/D", start=number)
        layout = (page.extract_text(extraction_mode="layout") or "").replace("\x00", "")
        text_blocks.append(f"=== 第{number}页 ===\n{layout.rstrip()}\n")

    title = f"{company['short']}{company['year']}年年度报告_节选"
    with tempfile.TemporaryDirectory(dir=company_dir) as tmp:
        stage = Path(tmp)
        excerpt_pdf = stage / f"{title}.pdf"
        excerpt_txt = stage / f"{title}.txt"
        metadata = stage / "meta.json"
        with excerpt_pdf.open("wb") as output:
            writer.write(output)
        excerpt_txt.write_text("\n".join(text_blocks), encoding="utf-8")
        meta = {
            **company,
            "role": "blind_v2",
            "url": url,
            "announcement_title": announcement_title,
            "sha256_original": digest,
            "original_pages": len(texts),
            "selected_pages": selected,
            "excerpt_pdf": excerpt_pdf.name,
            "sha256_excerpt_pdf": sha256(excerpt_pdf),
            "excerpt_txt": excerpt_txt.name,
        }
        metadata.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        for path in (excerpt_pdf, excerpt_txt, metadata):
            path.replace(company_dir / path.name)
    return meta


def _write_sources(metas: list[dict]) -> None:
    lines = [
        "# Week 4 盲测年报数据来源",
        "",
        "数据来自巨潮资讯网披露的 A 股年度报告。节选 PDF 保留原文页签，表中的节选页为原 PDF 的页序。",
        "",
        "| 公司 | 代码 | 行业 | 原文 URL | 原文 SHA-256 | 原文页数 | 节选页 |",
        "|---|---|---|---|---|---|---|",
    ]
    for meta in metas:
        selected = "；".join(
            f"{section} {','.join(map(str, numbers))}"
            for section, numbers in meta["selected_pages"].items() if numbers
        )
        lines.append(
            f"| {meta['name']} | {meta['code']} | {meta['industry']} | {meta['url']} | "
            f"`{meta['sha256_original']}` | {meta['original_pages']} | {selected} |"
        )
    (BLIND / "SOURCES.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _check_reports(companies: list[dict]) -> int:
    failed = False
    for company in companies:
        slug = company["slug"]
        company_dir = BLIND / slug
        original = company_dir / "original" / "report.pdf"
        meta = _read_meta(company_dir)
        if not original.is_file() or not meta or not meta.get("sha256_original"):
            print(f"{slug} MISSING report.pdf or recorded SHA-256")
            failed = True
            continue
        digest = sha256(original)
        expected = meta["sha256_original"]
        if digest == expected:
            print(f"{slug} OK {digest}")
        else:
            print(f"{slug} MISMATCH expected {expected}, got {digest}")
            failed = True
    return int(failed)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--resolve-only", action="store_true", help="Resolve and print PDF URLs")
    mode.add_argument("--check", action="store_true", help="Verify local originals against recorded SHA-256 digests")
    parser.add_argument("--only", help="Comma-separated company slugs")
    args = parser.parse_args()
    known = {company["slug"] for company in BLIND_COMPANIES}
    only = known if args.only is None else {slug.strip() for slug in args.only.split(",") if slug.strip()}
    if not only or only - known:
        parser.error(f"--only expects known company slugs ({', '.join(sorted(known))})")
    companies = [company for company in BLIND_COMPANIES if company["slug"] in only]

    if args.check:
        return _check_reports(companies)
    if args.resolve_only:
        for company in companies:
            url, title = resolve_cninfo_pdf_url(company["code"], company["column"], company["year"])
            print(company["slug"], url, title)
        return 0

    metas = []
    for company in BLIND_COMPANIES:
        slug = company["slug"]
        if slug in only:
            meta = _prepare_report(company)
            print(slug, meta["selected_pages"])
        else:
            meta = _read_meta(BLIND / slug)
        if meta is not None:
            metas.append(meta)
    _write_sources(metas)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
