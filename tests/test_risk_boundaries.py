"""RISK 阈值边界：恰好等于阈值 → pass；越过阈值 0.01 万元 → hit；高档阈值同理。阈值读自 config/rules.json。"""
from decimal import Decimal as D

import pytest

from src.materials.parser import FieldValue, ParsedDoc
from src.rules.engine import load_rules_config, run_rules

TH = {k: D(v) for k, v in load_rules_config()["thresholds"].items()}


def fv(x):
    return FieldValue(D(str(x)), 1, "")


def fs(cur: dict, prev: dict | None = None, year=2025):
    d = ParsedDoc(filename="fs.txt", doc_type="financial_statement", pages=[], year=year)
    d.statement = {"cur": {k: fv(v) for k, v in cur.items()}, "prev": {k: fv(v) for k, v in (prev or {}).items()}}
    return d


def gl(amount, net_assets, outstanding):
    d = ParsedDoc(filename="gl.txt", doc_type="guarantee_letter", pages=[])
    d.fields = {"amount": fv(amount), "net_assets": fv(net_assets), "outstanding": fv(outstanding)}
    return d


APP = {"amount_wan": "1", "apply_date": "2026-11-01", "company_name": "x", "credit_code": "x", "guarantee_type": "保证",
       "term_months": 12}


def run(rule_id, docs, app=None):
    res = [r for r in run_rules(app or APP, list(enumerate(docs, 1))) if r.rule_id == rule_id]
    assert len(res) == 1
    return res[0].status, res[0].severity


def test_thresholds_are_what_the_tests_assume():
    assert TH["revenue_drop_medium"] == D("0.30") and TH["revenue_drop_high"] == D("0.50")
    assert TH["debt_ratio_medium"] == D("0.70") and TH["debt_ratio_high"] == D("0.85")
    assert TH["guarantee_to_net_assets_high"] == D("0.50") and TH["guarantor_total_exposure_high"] == D("1.00")
    assert TH["loan_to_revenue_medium"] == D("0.30")


@pytest.mark.parametrize("cur,expect", [
    ("70.00", ("pass", "medium")),      # 降幅恰好 30%
    ("69.99", ("hit", "medium")),       # 30.01%
    ("50.00", ("hit", "medium")),       # 恰好 50%：仍是 medium
    ("49.99", ("hit", "high")),         # 50.01%
    ("130", ("pass", "medium")),        # 增长
])
def test_risk001_revenue_drop(cur, expect):
    assert run("RISK-001", [fs({"营业收入": cur}, {"营业收入": "100"})]) == expect


@pytest.mark.parametrize("debt,expect", [
    ("70.00", ("pass", "medium")), ("70.01", ("hit", "medium")),
    ("85.00", ("hit", "medium")), ("85.01", ("hit", "high")),
])
def test_risk002_debt_ratio(debt, expect):
    assert run("RISK-002", [fs({"负债合计": debt, "资产总计": "100"})]) == expect


@pytest.mark.parametrize("cur,prev,expect", [
    ("0", "10", ("pass", "medium")),          # 利润为 0 不算亏损
    ("-0.01", "0", ("hit", "medium")),         # 由盈（含 0）转亏
    ("-0.01", "-0.01", ("hit", "high")),       # 连续两年亏损
])
def test_risk003_profit(cur, prev, expect):
    assert run("RISK-003", [fs({"净利润": cur}, {"净利润": prev})]) == expect


@pytest.mark.parametrize("cur,prev,status", [("0", "-1", "pass"), ("-0.01", "-0.01", "hit"), ("-5", "3", "pass")])
def test_risk004_cashflow(cur, prev, status):
    k = "经营活动产生的现金流量净额"
    assert run("RISK-004", [fs({k: cur}, {k: prev})])[0] == status


@pytest.mark.parametrize("amount,status", [("50.00", "pass"), ("50.01", "hit")])
def test_risk005_guarantee_to_net_assets(amount, status):
    assert run("RISK-005", [gl(amount, "100", "0")])[0] == status


@pytest.mark.parametrize("outstanding,status", [("50.00", "pass"), ("50.01", "hit")])
def test_risk006_total_exposure(outstanding, status):
    assert run("RISK-006", [gl("50", "100", outstanding)])[0] == status


@pytest.mark.parametrize("amount,status", [("30.00", "pass"), ("30.01", "hit")])
def test_risk007_loan_to_revenue(amount, status):
    assert run("RISK-007", [fs({"营业收入": "100"})], {**APP, "amount_wan": amount})[0] == status


def test_zero_or_missing_denominators_skip_not_crash():
    assert run("RISK-001", [fs({"营业收入": "10"}, {"营业收入": "0"})])[0] == "skipped"
    assert run("RISK-002", [fs({"负债合计": "1", "资产总计": "0"})])[0] == "skipped"
    assert run("RISK-005", [gl("1", "0", "0")])[0] == "skipped"
    assert run("RISK-007", [fs({"营业收入": "0"})])[0] == "skipped"
