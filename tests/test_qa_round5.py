"""第 5 轮（holdout4 失败分析后的通用修复）：勾稽答案带数、路由收紧、跨表核对、差额计算、近义串扰拒答、抽取选句。
用例是行为断言，题面与 holdout4 / dev4 不同；holdout5 不在任何测试里出现。"""
import tempfile
from pathlib import Path

import pytest

from src import config
from src.db.database import Database
from src.eval_runner import AS_OF, eval_qa
from src.rag import qa
from src.workflow.service import PrecheckService

real = pytest.mark.skipif(not (config.REAL_DIR / "SOURCES.md").exists(), reason="缺少 data/real")


@pytest.fixture(scope="module")
def ask():
    t = tempfile.mkdtemp()
    svc = PrecheckService(Database(Path(t) / "e.db"), Path(t) / "u", as_of=AS_OF)
    apps = {}

    def _ask(slug, q):
        if slug not in apps:
            apps[slug] = svc.create_from_real(slug, "user:eval_bot")["id"]
        return svc.ask(apps[slug], q, "user:eval_bot")
    return _ask


# ---------------- 纯函数
def test_merge_wrapped_rejoins_negation_and_cells_but_not_table_rows():
    out = qa._merge_wrapped(["报告期内，本公司及本公司现任董事、监事、高级管理人员、控股股东、实际控制人不",
                             "存在受有权机关处罚的情况。", "担保余额合计", "（A4）", "412,848.41",
                             "流动资产合计 1,000.00 900.00", "非流动资产合计 2,000.00 1,800.00"])
    assert "不存在受有权机关处罚" in out[0]
    assert out[1] == "担保余额合计 （A4） 412,848.41"
    assert out[2].startswith("流动资产合计") and out[3].startswith("非流动资产合计")


def test_merge_wrapped_keeps_key_value_lines_apart():
    out = qa._merge_wrapped(["借款用途：采购数控机床原材料及支付上游供应商货款，期限一年，按季付息到期还本",
                             "还款来源：主营业务销售回款"])
    assert len(out) == 2


def test_shape_bonus_prefers_balance_total_and_firm_name():
    q = "对外担保余额合计是多少"
    assert qa._shape_bonus(q, "报告期末实际对外担保余额合计 412,848.41") > qa._shape_bonus(q, "对外担保额度合计 （A3）")
    q = "哪家会计师事务所做的审计"
    assert qa._shape_bonus(q, "境内会计师事务所名称 某某会计师事务所（特殊普通合伙）") > \
        qa._shape_bonus(q, "境内会计师事务所注册会计师姓名 张三、李四")


def test_answer_guard_neighbor_item_and_year():
    class C:  # 最小 chunk 桩
        year = 2024
    assert qa._answer_guard("前五名供应商采购额是多少", set(), C, ["前五名客户销售额 530,599万元"])
    assert qa._answer_guard("对外担保余额是多少", set(), C, ["公司对外担保情况（不包括对子公司的担保）"])
    assert qa._answer_guard("2023年前五名客户销售额是多少", {2023}, C, ["前五名客户合计销售金额（元） 32,115,902,791.82"])
    assert not qa._answer_guard("2023年资产负债率是多少", {2023}, C, ["资产负债率 73.66% 73.22%"])
    assert not qa._answer_guard("前五名供应商合计采购金额是多少", set(), C, ["前五名供应商合计采购金额（元） 3,717,358,549.02"])


def test_raw_decimal_parsing():
    assert str(qa._raw_dec("(49,478,429,211.96)")[0]) == "-49478429211.96"
    assert qa._raw_dec("5,975,451") == (qa._raw_dec("5975451")[0], 0)


# ---------------- 真实年报上的行为
@real
def test_rule_answer_emits_total_and_cash_synonyms(ask):
    a = ask("yutong_600066", "宇通年初现金加上本年净增加额，跟年末现金余额一致吗")
    assert a["route"] == "rule_check" and "FIN-011" in a["answer"] and "FIN-001" not in a["answer"]
    assert "8,414,559,401.82" in a["answer"]          # 年末现金（原表元）
    a = ask("gree_000651", "格力资产负债表平衡吗")
    assert "368,031,704,522.86" in a["answer"]


@real
def test_profit_statement_name_does_not_route_to_net_profit_rule(ask):
    a = ask("zoomlion_000157", "中联主要会计数据里的营业收入，跟利润表的一致吗")
    assert a["route"] == "cross_check" and "FIN-004" not in a["answer"]
    assert "45,478,184,506.84" in a["answer"] and a["answer"].startswith("跨表核对一致")


@real
def test_difference_question_uses_decimal_subtraction(ask):
    a = ask("sany_600031", "三一净利润和归母净利润差多少")
    assert a["route"] == "structured_diff" and "117,087" in a["answer"]   # 少数股东损益（千元）


@real
def test_near_miss_refusals(ask):
    for slug, q in [("conch_600585", "海螺前五名供应商采购金额是多少"),
                    ("vanke_000002", "万科境外收入是多少"),
                    ("zoomlion_000157", "中联有息负债余额多少"),
                    ("yutong_600066", "宇通2023年前五名客户销售额占比是多少")]:
        a = ask(slug, q)
        assert a["refused"], (q, a["answer"][:80])


@real
def test_non_statement_facts_not_refused(ask):
    a = ask("zoomlion_000157", "中联罚款罚了多少钱")
    assert not a["refused"] and ("363,422.61" in a["answer"] or "310,000" in a["answer"])
    a = ask("vanke_000002", "万科有没有吃官司")
    assert not a["refused"] and "无重大诉讼" in a["answer"]


@real
def test_dev4_floor():
    """dev4 是第 5 轮调参用的自写开发集（会被拟合）；第 5 轮后实测 24/26、P 8/9、R 8/8，只设防退化下限。"""
    t = tempfile.mkdtemp()
    svc = PrecheckService(Database(Path(t) / "e.db"), Path(t) / "u", as_of=AS_OF)
    h = eval_qa(svc, modes=("hybrid",), gold_file="qa_real_dev4.json")["hybrid"]
    assert h["answer_accuracy"] >= 0.88 and h["refusal"]["recall"] >= 0.99 and h["refusal"]["precision"] >= 0.85
