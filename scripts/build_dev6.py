"""Build dev6 (round-8 tuning set) on the original 6 companies only.

Questions are self-authored with new wording. They do not copy holdout7
items (and do not use the 4 unseen companies). Other-company names are
invented and appear in no meta.json, so the subject guard cannot depend
on a known-company list. This set will be fit; it is not a generalization score.
"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data/eval/qa_real_dev6.json"

FILE = {
    "gree_000651": "格力电器2024年年度报告_节选",
    "sany_600031": "三一重工2024年年度报告_节选",
    "vanke_000002": "万科A2024年年度报告_节选",
    "yutong_600066": "宇通客车2024年年度报告_节选",
    "conch_600585": "海螺水泥2024年年度报告_节选",
    "zoomlion_000157": "中联重科2024年年度报告_节选",
}


def Q(i, slug, q, cat, answerable, expect=None, page=None):
    item = {
        "id": f"RD6-{i:02d}",
        "sample": f"real:{slug}",
        "q": q,
        "answerable": answerable,
        "cat": cat,
    }
    if answerable:
        item["expect_file"] = [FILE[slug]]
        item["expect_page"] = page if isinstance(page, list) else [page]
        item["expect_answer_any"] = expect
    return item


items = [
    # --- other-company refusal: names / tickers that appear in no meta.json ---
    Q(1, "gree_000651", "华东医药2024年营业收入有多少？", "拒答-其他公司", False),
    Q(2, "sany_600031", "某某药业去年的研发费用是多少？", "拒答-其他公司", False),
    Q(3, "yutong_600066", "宁波银行2024年归母净利润是多少？", "拒答-其他公司", False),
    Q(4, "conch_600585", "美的集团年末存货还有多少？", "拒答-其他公司", False),
    Q(5, "zoomlion_000157", "股票代码600519那家公司2024年营业收入是多少？", "拒答-其他公司", False),
    Q(6, "vanke_000002", "青岛啤酒股份2024年营收多少？", "拒答-其他公司", False),
    # --- negative controls: own company by short name, derived short, ticker, 本公司 ---
    Q(7, "gree_000651", "格力电器2024年基本每股收益是多少？", "负例-本公司简称", True,
      [["5.83"]], 7),
    Q(8, "gree_000651", "000651在2024年的基本每股收益是多少？", "负例-本公司代码", True,
      [["5.83"]], 7),
    Q(9, "sany_600031", "三一2024年基本每股收益是多少？", "负例-本公司简称", True,
      [["0.7061"]], 5),
    Q(10, "yutong_600066", "股票代码600066的公司2024年基本每股收益是多少？", "负例-本公司代码", True,
      [["1.86"]], 5),
    Q(11, "vanke_000002", "万科A 2024年基本每股收益是多少？", "负例-本公司简称", True,
      [["-4.17"], ["(4.17)"], ["（4.17）"]], 11),
    Q(12, "gree_000651", "格力2024年每股收益是多少？", "负例-本公司简称短", True,
      [["5.83"]], 7),
    Q(13, "gree_000651", "本公司2024年基本每股收益是多少？", "负例-本公司泛称", True,
      [["5.83"]], 7),
    # --- EPS synonym (should not refuse) ---
    Q(14, "conch_600585", "海螺水泥2024年EPS是多少？", "简称同义-EPS", True,
      [["1.46"]], 10),
    Q(15, "zoomlion_000157", "中联重科2024年的EPS报了多少？", "简称同义-EPS", True,
      [["0.41"]], 7),
    # --- missing item in excerpt: refuse, do not return a neighbor number ---
    Q(16, "conch_600585", "海螺报告期末对外担保余额还有多少？", "拒答-未节选", False),
    Q(17, "vanke_000002", "万科前五名客户合计卖了多少？", "拒答-未节选", False),
    # --- yes/no event questions (处罚/整改/诉讼), including checkbox wording ---
    Q(18, "gree_000651", "格力报告期内有没有受到处罚、需要整改的情况？", "事项-处罚整改", True,
      [["不存在处罚"], ["没有处罚"], ["无处罚"], ["不存在", "处罚"], ["没有", "处罚"]], 83),
    Q(19, "sany_600031", "三一本年度有没有重大诉讼或者仲裁？", "事项-诉讼", True,
      [["无重大诉讼"], ["没有重大诉讼"], ["不存在重大诉讼"], ["没有", "重大诉讼"]], 65),
    Q(20, "conch_600585", "海螺报告期内有没有受到处罚？", "事项-处罚整改", True,
      [["不存在", "处罚"], ["没有", "处罚"], ["无处罚"]], 74),
    # --- auditor change / current appointment ---
    Q(21, "conch_600585", "海螺2024年改聘之后，现在的境内审计师是哪家？", "改聘-现聘", True,
      [["安永华明"], ["安永"]], 74),
    Q(22, "zoomlion_000157", "中联现在聘任的境内会计师事务所是哪家？", "改聘-现聘", True,
      [["毕马威华振"], ["毕马威"]], 123),
    Q(23, "sany_600031", "三一目前境内年审事务所请的是哪家？", "改聘-现聘", True,
      [["安永华明"], ["安永"]], 65),
    # --- auditor name in the question must not be treated as the subject company ---
    Q(24, "sany_600031", "三一现在聘的是不是安永华明会计师事务所？", "负例-事务所名", True,
      [["安永华明"], ["安永"]], 65),
]

assert len(items) == 24
n_ans = sum(1 for it in items if it["answerable"])
n_ref = sum(1 for it in items if not it["answerable"])
doc = {
    "_note": (
        "dev6：第 8 轮调参用开发集，本流程自写（2026-11-12），按 FAILURE_HOLDOUT7 的错误类、"
        "在原 6 家公司上换问法编写，未复用 holdout7 题面，也未使用恒瑞/伊利/海康/长江电力；"
        "「其他公司」题使用任何 meta.json 中都不出现的名称（华东医药、某某药业、宁波银行、"
        "美的集团、青岛啤酒股份、代码 600519），用于验证主体守卫不依赖已知公司名单；"
        "会被拟合，不代表泛化。"
    ),
    "items": items,
}
OUT.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
print(f"wrote {OUT}  n={len(items)} answerable={n_ans} refuse={n_ref}")


if __name__ == "__main__":
    pass
