"""第 7 轮：存量现金 vs 流量科目、同比变动用 Decimal 计算、摘要表第三年、分地区收入列。
题面不复用 holdout1 / qa_holdout / qa_gold 原文；holdout6 不在任何测试里出现。"""
import tempfile
from pathlib import Path

import pytest

from src import config
from src.db.database import Database
from src.eval_runner import AS_OF
from src.rag import qa
from src.workflow.service import PrecheckService

real = pytest.mark.skipif(not (config.REAL_DIR / "SOURCES.md").exists(), reason="缺少 data/real")


def _svc():
    t = tempfile.mkdtemp()
    return PrecheckService(Database(Path(t) / "e.db"), Path(t) / "u", as_of=AS_OF)


@pytest.fixture(scope="module")
def ask():
    svc = _svc()
    apps = {}

    def _ask(slug, q):
        if slug not in apps:
            apps[slug] = svc.create_from_real(slug, "user:eval_bot")["id"]
        return svc.ask(apps[slug], q, "user:eval_bot")

    return _ask


def test_unglue_concatenated_amounts():
    s = qa._unglue_amounts("45,478,184,506.8447,074,853,106.11")
    assert "45,478,184,506.84" in s and "47,074,853,106.11" in s
    assert qa._unglue_amounts("0.1234") == "0.1234"  # 每股收益这类四位小数不能被切开


def test_change_question_detected():
    assert qa._is_change_q("营收比上年掉了多少")
    assert qa._is_change_q("营业收入同比增减幅度")
    assert not qa._is_change_q("营业收入是多少")
    assert not qa._is_change_q("短期借款有多少")


def test_cash_stock_not_cash_flow_field():
    fields = {"货币资金", "期末现金及现金等价物余额", "投资支付的现金", "吸收投资收到的现金",
              "现金及现金等价物净增加额", "经营活动产生的现金流量净额"}
    assert qa._prefer_cash_field("账上还剩多少现金", fields) == "货币资金"
    assert qa._prefer_cash_field("手头的现金有多少", fields) == "货币资金"
    assert qa._prefer_cash_field("货币资金期末余额", fields) == "货币资金"
    # 点名现金及现金等价物时不要改写成货币资金
    assert qa._prefer_cash_field("期末现金及现金等价物余额是多少", fields) is None
    assert qa._prefer_cash_field("账面上的现金及等价物年末多少", fields) is None
    assert qa._prefer_cash_field("投资支付的现金是多少", fields) is None
    assert qa._prefer_cash_field("经营现金流净额是多少", fields) is None
    assert qa._prefer_cash_field("发行债券拿到了多少现金", fields) is None


def test_audit_opinion_and_customer_guards():
    C = type("C", (), {"year": 2025})()
    assert qa._answer_guard("审计意见是什么类型", set(), C, ["类型：有限责任公司 法定代表人：周某明"])
    assert not qa._answer_guard("审计意见是什么类型", set(), C, ["审计意见：标准无保留意见"])
    assert qa._answer_guard("账上的现金有多少", set(), C, ["投资支付的现金  2,629,422,004.70"])
    assert qa._answer_guard("主要卖给谁", set(), C, ["3. 税收优惠：农产品初级销售免征企业所得税。"])


@real
def test_cash_on_books_uses_balance_sheet(ask):
    """「账上/手头现金」走货币资金，不能答成现金流量表里「投资支付的现金」这类流量科目。"""
    a = ask("vanke_000002", "手头还剩多少现金")
    assert not a["refused"] and a["route"] == "structured"
    assert "88,162,865,022.03" in a["answer"]
    assert "投资支付" not in a["answer"] and "吸收投资" not in a["answer"]


@real
def test_yoy_decline_is_difference_not_level(ask):
    """比上年下降/掉了多少要用本期与上期的差或幅度，不能只回本期营收。"""
    a = ask("conch_600585", "营业收入较去年下降了多少")
    assert not a["refused"] and a["route"] == "structured_yoy"
    assert "35.51" in a["answer"]
    # 不能只给本期余额而不给变动
    assert "下降" in a["answer"] or "幅度" in a["answer"]


@real
def test_sales_amount_routes_to_revenue_not_top5(ask):
    a = ask("sany_600031", "这一年的销售收入是多少")
    assert not a["refused"] and "营业收入" in a["answer"]
    assert "前五名客户" not in a["answer"]


@real
def test_loss_and_rd_spend_structured(ask):
    a = ask("vanke_000002", "去年净亏损是多少")
    assert not a["refused"] and ("48,703,934,402.33" in a["answer"] or "49,478,429,211.96" in a["answer"])
    a = ask("zoomlion_000157", "研发投入花了多少")
    assert not a["refused"] and "2,768,640,061.34" in a["answer"]


@real
def test_keydata_third_year_revenue(ask):
    """主要会计数据常有第三年比较列；问 2022 年应取该列，不能用 2024 年数顶替。"""
    a = ask("zoomlion_000157", "2022年的营业收入是多少")
    assert not a["refused"] and "41,631,497,729.32" in a["answer"]
    assert "45,478,184,506.84" not in a["answer"]


@real
def test_regional_revenue_column(ask):
    a = ask("yutong_600066", "分地区的海外销售收入是多少")
    assert not a["refused"] and "1,520,028.24" in a["answer"]
    # 问题里带公司简称时，不能把简称当成唯一限定词而找不到地区行
    a = ask("yutong_600066", "宇通的海外销售营业收入是多少")
    assert not a["refused"] and "1,520,028.24" in a["answer"]


def test_audit_opinion_not_company_type():
    svc = _svc()
    aid = svc.create_from_sample("A_huaheng", "user:eval_bot")["id"]
    a = svc.ask(aid, "审计意见的类型是什么", "user:eval_bot")
    assert not a["refused"] and "标准无保留意见" in a["answer"]
    assert "有限责任公司" not in a["answer"]


def test_main_customers_not_tax_preference():
    svc = _svc()
    aid = svc.create_from_sample("D_jiahe", "user:eval_bot")["id"]
    a = svc.ask(aid, "产品主要卖给什么渠道", "user:eval_bot")
    assert not a["refused"] and "商超" in a["answer"]
    assert "税收优惠" not in a["answer"]
