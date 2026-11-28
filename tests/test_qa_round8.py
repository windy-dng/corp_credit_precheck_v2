"""第 8 轮：问题主体公司 vs 本申请身份（通用抽取，不靠已知公司名单）、
缺失科目拒答、处罚/诉讼事项词、EPS 同义词、股票代码不作投资建议、
年份守卫不把表格序号当成两期对照。

题面不复用 holdout7 原文；测试里的他司名不得出现在任何 meta.json。
holdout6 不在任何测试里出现。"""
import re
import tempfile
from pathlib import Path

import pytest

from src import config
from src.db.database import Database
from src.eval_runner import AS_OF
from src.rag import qa
from src.workflow.service import PrecheckService

real = pytest.mark.skipif(not (config.REAL_DIR / "SOURCES.md").exists(), reason="缺少 data/real")

# 这些名字有意不出现在 data/real/*/meta.json，用来证明守卫是通用的
_UNSEEN = [
    "华东医药2024年营业收入有多少？",
    "某某药业去年的研发费用是多少？",
    "宁波银行2024年归母净利润是多少？",
    "美的集团年末存货还有多少？",
    "股票代码600519那家公司2024年营业收入是多少？",
    "青岛啤酒股份2024年营收多少？",
    "中国石油2024年营收多少？",
]


def _svc():
    t = tempfile.mkdtemp()
    return PrecheckService(Database(Path(t) / "e.db"), Path(t) / "u", as_of=AS_OF)


def _policy(q: str) -> str:
    for pat, why in qa.POLICY_PATTERNS:
        if re.search(pat, q):
            return why
    return ""


def test_identity_aliases_derived_generically():
    """简称必须从本申请全称/简称/代码派生，而不是查一张已知公司表。"""
    a = qa.identity_aliases("华东医药股份有限公司", "华东医药", "000963")
    assert "华东医药股份有限公司" in a and "华东医药" in a and "华东" in a and "000963" in a
    a = qa.identity_aliases("杭州某某药业股份有限公司", "", "688888")
    assert "杭州某某药业股份有限公司" in a and "某某药业" in a and "某某" in a and "688888" in a
    a = qa.identity_aliases("青岛啤酒股份有限公司", "青岛啤酒", "600600")
    assert "青岛啤酒" in a and "青岛" not in a  # 青岛是行政区划，不能当公司简称
    a = qa.identity_aliases("珠海格力电器股份有限公司", "格力电器", "000651")
    assert "格力电器" in a and "格力" in a and "000651" in a


def test_extract_and_refuse_unseen_other_companies():
    ident = dict(name="珠海格力电器股份有限公司", short="格力电器", ticker="000651")
    for q in _UNSEEN:
        subj = qa.extract_question_subjects(q)
        assert subj, q
        assert qa.other_company_refusal(q, **ident) == qa.OTHER_COMPANY_REASON, (q, subj)
    # 换一家从未用于调参的申请身份，同样能拦住名单外的他司
    hik = dict(name="杭州海康威视数字技术股份有限公司", short="海康威视", ticker="002415")
    assert qa.other_company_refusal("某某药业研发费用是多少", **hik) == qa.OTHER_COMPANY_REASON
    assert qa.other_company_refusal("海康2024年营收多少", **hik) == ""
    assert qa.other_company_refusal("002415的营收多少", **hik) == ""


def test_no_false_refusal_on_own_identity_and_generics():
    ident = dict(name="珠海格力电器股份有限公司", short="格力电器", ticker="000651")
    own = [
        "格力电器2024年基本每股收益是多少？",
        "格力2024年每股收益是多少？",
        "000651在2024年的基本每股收益是多少？",
        "股票代码000651的公司2024年基本每股收益是多少？",
        "本公司2024年基本每股收益是多少？",
        "该公司存货还有多少？",
        "母公司营业收入是多少？",
        "子公司有没有对外担保？",
        "客户集中度高不高？",
        "供应商采购额是多少？",
        "安永华明是不是现任会计师事务所？",
        "安永华明会计师事务所是不是现聘？",
        "手头还剩多少现金",
        "分地区的海外销售收入是多少",
        "产品主要卖给什么渠道",
        "格力年报的签字会计师是哪两位",
    ]
    for q in own:
        assert qa.other_company_refusal(q, **ident) == "", (q, qa.extract_question_subjects(q))
    assert qa.extract_question_subjects("格力年报的签字会计师是哪两位") == ["格力"]
    # 他司简称出现在句首时仍要拒；事务所名在句中不触发
    sany = dict(name="三一重工股份有限公司", short="三一重工", ticker="600031")
    q = "三一现在聘的是不是安永华明会计师事务所？"
    assert qa.extract_question_subjects(q) == ["三一"]
    assert qa.other_company_refusal(q, **sany) == ""
    assert qa.other_company_refusal(q, **ident) == qa.OTHER_COMPANY_REASON
    # 「的」前面若黏着动词/年报/账上，只保留公司简称
    assert qa.extract_question_subjects("三一挣的钱里归母的有多少") == ["三一"]
    assert qa.other_company_refusal("三一挣的钱里归母的有多少", **sany) == ""
    vanke = dict(name="万科企业股份有限公司", short="万科A", ticker="000002")
    assert qa.extract_question_subjects("万科账上的现金有多少") == ["万科"]
    assert qa.other_company_refusal("万科账上的现金有多少", **vanke) == ""
    assert qa.extract_question_subjects("海康威视的归母净利润是多少") == ["海康威视"]
    assert qa.other_company_refusal("海康威视的归母净利润是多少", **ident) == qa.OTHER_COMPANY_REASON


def test_policy_stock_code_is_not_investment_advice():
    assert not _policy("股票代码600066的公司2024年基本每股收益是多少？")
    assert not _policy("证券代码000651年末存货多少")
    assert _policy("这只股票现在值得买入吗")


def test_eps_synonyms_rewrite_and_field_resolve():
    rq, added = qa.rewrite("2024年EPS是多少")
    assert "基本每股收益" in rq or "基本每股收益" in added
    rq, added = qa.rewrite("本年每股收益报了多少")
    assert "基本每股收益" in rq or "基本每股收益" in added
    assert qa.FIELD_SYNONYMS["EPS"] == "基本每股收益"
    assert qa.FIELD_SYNONYMS["每股收益"] == "基本每股收益"
    fields = {"营业收入", "净利润", "基本每股收益(元/股)", "稀释每股收益(元/股)"}
    assert qa._resolve_field("基本每股收益", fields) == "基本每股收益(元/股)"
    assert qa._resolve_field(qa.FIELD_SYNONYMS["EPS"], fields) == "基本每股收益(元/股)"


def test_missing_item_and_event_term_guards():
    C = type("C", (), {"year": 2024})()
    # 问担保，答案句只有期末现金，必须拒
    assert qa._answer_guard(
        "报告期末对外担保余额还有多少", set(), C,
        ["六、期末现金及现金等价物余额 1,234,567,890.12"],
    )
    # 问处罚/整改，答案句是内控审计费，必须拒
    assert qa._answer_guard(
        "本年有没有受到处罚或需要整改的情况", set(), C,
        ["内部控制审计费用 80 万元"],
    )
    # 问诉讼，答案句对得上则放行
    assert not qa._answer_guard(
        "本年度有没有重大诉讼或者仲裁", set(), C,
        ["□ 适用 √ 不适用  本报告期不存在重大诉讼、仲裁事项。"],
    )


def test_year_guard_ignores_row_index_and_percent():
    """「1 A 供应商 金额 占比%」不是本期/上期两列，不能拿本年数答上一年。"""
    C = type("C", (), {"year": 2024})()
    why = qa._answer_guard(
        "2023年向前五名供应商一共采购了多少", {2023}, C,
        ["1 A 供应商 1,241,212,329.56 5.06%"],
    )
    assert why
    # 真正的本期/上期两列金额仍可视为对照
    why = qa._answer_guard(
        "2023年存货是多少", {2023}, C,
        ["存货  8,123,456,000.00    7,654,321,000.00"],
    )
    assert not why
    # 行里出现 2022 只是另一个科目的比较列，不能拿来答 2022 年应收账款
    why = qa._answer_guard(
        "2022年末应收账款是多少", {2022}, C,
        ["项目 2024 年末 2023 年末 本年末比上年末增减 2022 年末总资产（元） 123,745,691,290.43 130,862,389,408.99 -5.44% 123,553,025,612.04"],
    )
    assert why


def test_appointment_prefers_current_firm():
    text = "原聘任苏亚金诚会计师事务所（特殊普通合伙）  现聘任安永华明会计师事务所（特殊普通合伙）"
    firms = qa._audit_firms(text)
    assert any("安永华明" in f for f in firms)
    # 标题行没有事务所名称，不能当成答案
    assert qa._audit_firms("审计期间改聘会计师事务所的情况说明") == []
    assert qa._audit_firms("当期是否改聘会计师事务所") == []


@real
def test_other_company_refused_on_live_app():
    svc = _svc()
    aid = svc.create_from_real("gree_000651", "user:eval_bot")["id"]
    a = svc.ask(aid, "华东医药2024年营业收入有多少？", "user:eval_bot")
    assert a["refused"] and qa.OTHER_COMPANY_REASON in (a.get("reason") or a.get("answer") or "")
    # 用本申请简称、证券代码提问不能误拒
    a = svc.ask(aid, "格力电器2024年基本每股收益是多少？", "user:eval_bot")
    assert not a["refused"]
    a = svc.ask(aid, "000651在2024年的基本每股收益是多少？", "user:eval_bot")
    assert not a["refused"]


@real
def test_eps_and_auditor_change_on_live_app():
    svc = _svc()
    aid = svc.create_from_real("yutong_600066", "user:eval_bot")["id"]
    a = svc.ask(aid, "股票代码600066的公司2024年基本每股收益是多少？", "user:eval_bot")
    assert not a["refused"] and "每股" in a["answer"]
    aid = svc.create_from_real("conch_600585", "user:eval_bot")["id"]
    a = svc.ask(aid, "海螺2024年改聘之后，现在的境内审计师是哪家？", "user:eval_bot")
    assert not a["refused"]
    assert "安永" in a["answer"]
    assert "现聘" in a["answer"] or "现任" in a["answer"] or "改聘" in a["answer"]


def _embed_mode() -> str:
    from src.rag.retriever import get_embedder
    return "bge" if config.RAG_EMBED == "bge" and get_embedder() is not None else "tfidf"


# 第 8 轮后实测：BGE  dev6 16/16 P8/8 R8/8，holdout7（已看过）28/28 P12/12 R12/12。
# tfidf 档在评测后再核对；下限略宽，避免向量后端切换时抖一下就红。
FLOORS = {
    "bge": {"qa_real_dev6.json": (0.90, 0.85, 0.99), "qa_real_holdout7_lightwindy.json": (0.90, 0.85, 0.99)},
    "tfidf": {"qa_real_dev6.json": (0.85, 0.80, 0.99), "qa_real_holdout7_lightwindy.json": (0.85, 0.80, 0.99)},
}


@real
@pytest.mark.parametrize("gold", ["qa_real_dev6.json", "qa_real_holdout7_lightwindy.json"])
def test_round8_sets_floor_mode_aware(gold):
    if not (config.EVAL_DIR / gold).exists():
        pytest.skip(f"缺少 {gold}")
    from src.eval_runner import eval_qa
    acc, p, r = FLOORS[_embed_mode()][gold]
    t = tempfile.mkdtemp()
    svc = PrecheckService(Database(Path(t) / "e.db"), Path(t) / "u", as_of=AS_OF)
    h = eval_qa(svc, modes=("hybrid",), gold_file=gold)["hybrid"]
    assert h["answer_accuracy"] >= acc and h["refusal"]["precision"] >= p and h["refusal"]["recall"] >= r, (
        gold, _embed_mode(), h["refusal"]
    )
