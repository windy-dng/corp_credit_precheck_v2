"""第 9 轮：① 本公司简称从本申请自己的材料自动抽取并接入公司主体守卫；② eval 打分前归一化（v2）。

题面不复用任何 holdout 原文；测试里的公司都是虚构的或只取本申请自己的材料，holdout6 不出现。"""
import tempfile
from pathlib import Path

import pytest

from src import config
from src.db.database import Database
from src.eval_runner import AS_OF, SCORING_VERSION, answer_matches, normalize_for_match
from src.rag import qa
from src.workflow.service import PrecheckService

real = pytest.mark.skipif(not (config.REAL_DIR / "SOURCES.md").exists(), reason="缺少 data/real")

FULL = "浙江星河新材料集团股份有限公司"
TEXT = """第一节 释义
公司、本公司、星河新材          指   浙江星河新材料集团股份有限公司
星河集团                        指   星河控股集团有限公司
第二节 公司简介
公司的中文名称                  浙江星河新材料集团股份有限公司
公司的中文简称                  星河新材
股票种类   股票上市交易所   股票简称   股票代码   变更前股票简称
A股        上海证券交易所   星河新材   603999.SH  银杉材料
我们审计了浙江星河新材料集团股份有限公司（以下简称“星河股份”）财务报表
"""


def test_extract_self_aliases_from_own_material():
    names, tickers = qa.extract_self_aliases([TEXT], FULL)
    assert {"星河新材", "银杉材料", "星河股份"} <= names
    assert "603999" in tickers
    # 释义里别的主体（控股股东）不能被当成本公司
    assert "星河集团" not in names
    # 泛称不收
    assert not names & {"公司", "本公司"}


def test_extract_inline_short_and_ticker():
    names, tickers = qa.extract_self_aliases(["股票简称   云帆科技   股票代码   300999"], "云帆科技股份有限公司")
    assert names == {"云帆科技"} and tickers == {"300999"}
    # 正文里提到的别家证券代码（不与「股票简称」同行）不收
    names, tickers = qa.extract_self_aliases(["公司持有证券代码 600123 的股票"], "云帆科技股份有限公司")
    assert tickers == set()


def test_short_with_admin_prefix_and_subsequence_fallback():
    ident = dict(name="中国星河旅游集团免税股份有限公司", short="中国免税", ticker="601999")
    # 去掉行政区划前缀后的简称、简称的有序子序列（首字相同）都算本公司
    for q in ["免税年末存货是多少？", "中国免税2024年营业收入是多少？", "601999的营收多少？"]:
        assert qa.other_company_refusal(q, **ident) == "", (q, qa.extract_question_subjects(q))
    # 别家公司（不是简称子序列）仍要拒
    for q in ["中国中铁2024年营收多少？", "中信证券2024年营业收入有多少？", "中国平安的营收是多少？", "600888的营收多少？"]:
        assert qa.other_company_refusal(q, **ident) == qa.OTHER_COMPANY_REASON, q


def test_auto_aliases_feed_the_gate():
    names, tickers = qa.extract_self_aliases([TEXT], FULL)
    extra = tuple(names | tickers)
    # meta 里没给简称和代码，只靠材料抽取
    assert qa.other_company_refusal("银杉材料2024年营收多少？", FULL, "", "") == qa.OTHER_COMPANY_REASON
    assert qa.other_company_refusal("银杉材料2024年营收多少？", FULL, "", "", extra) == ""
    assert qa.other_company_refusal("603999的营收多少？", FULL, "", "", extra) == ""
    assert qa.other_company_refusal("星河的营收多少？", FULL, "", "", extra) == ""
    # 子序列兜底不能把别家「凑」出来
    for q in ["星海科技2024年营收多少？", "河钢股份的营收是多少？", "新华保险2024年营收多少？", "603998的营收多少？"]:
        assert qa.other_company_refusal(q, FULL, "", "", extra) == qa.OTHER_COMPANY_REASON, (q, qa.extract_question_subjects(q))


def test_subsequence_requires_same_first_char_and_short_only():
    shorts = {"宁远时代"}
    aliases = qa.identity_aliases("宁远时代新能源科技股份有限公司", "宁远时代", "300999")
    assert qa._subject_matches_identity("宁远", aliases, shorts)
    assert qa._subject_matches_identity("宁时", aliases, shorts)
    assert not qa._subject_matches_identity("远时", aliases, shorts)      # 首字不同
    assert not qa._subject_matches_identity("宁静", aliases, shorts)      # 不是简称子序列
    assert not qa._subject_matches_identity("新能科技", aliases, shorts)  # 只出现在全称里，不走兜底


@real
def test_service_extracts_aliases_from_uploaded_real_report():
    t = tempfile.mkdtemp()
    svc = PrecheckService(Database(Path(t) / "e.db"), Path(t) / "u", as_of=AS_OF)
    metas = svc.real_reports()
    slug = next(iter(sorted(metas)))
    app = svc.create_from_real(slug, "user:test")
    al = svc._self_aliases(app["id"], metas[slug]["name"])
    assert metas[slug]["short"] in al or str(metas[slug]["code"]) in al


def test_scoring_v2_normalization():
    assert SCORING_VERSION == "v2"
    assert normalize_for_match("合计 9.6 亿元") == "合计9.6亿"
    assert normalize_for_match("１２，３４５　万元") == "12,345万"
    assert answer_matches("涉及金额合计为人民币 9.6 亿元", [["9.6亿"]])
    assert not answer_matches("涉及金额合计为人民币 9.6 亿元", [["9.6亿"]], "v1")
    assert answer_matches("前五名客户 1,131,108.24 万元", [["1,131,108.24万"]])
    assert answer_matches("ＡＢ　无保留意见", [["AB", "无保留"]])
    # 归一化不能让不同数字对上
    assert not answer_matches("9.61 亿元", [["9.6亿"]])
    assert not answer_matches("合计 96 亿元", [["9.6亿"]])
    assert not answer_matches("合计 9.6 万元", [["9.6亿"]])
