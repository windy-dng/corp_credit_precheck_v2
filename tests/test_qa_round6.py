"""第 6 轮（holdout5 失败分析后的通用修复）：限定词拒答、主要会计数据多行标签取数（扣非）、产销量表按列取数、
关联财务公司存款按勾稽恒等式取数、相邻角色（董秘/会计师）不串、减法/三项勾稽答案带数。
题面与 holdout5 / dev5 都不同；holdout6 不在任何测试里出现。"""
import tempfile
from pathlib import Path

import pytest

from src import config
from src.db.database import Database
from src.eval_runner import AS_OF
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
def test_rows_with_labels_rebuilds_split_labels():
    rows = qa._rows_with_labels(["归属于上市公司股东的", "扣除非经常性损益后的", "净利润",
                                 "1,234,567 1,000,000 23.45%", "基本每股收益（元/股） 1.40 1.20"])
    assert rows[0][0] == "归属于上市公司股东的扣除非经常性损益后的净利润" and rows[0][1][0] == "1,234,567"
    assert rows[1][0].startswith("基本每股收益")


def test_qualifiers_pick_nouns_before_measure_word():
    assert "挖掘机" in qa._qualifiers("挖掘机销量多少台", "")
    assert qa._qualifiers("营业收入是多少", "") == []


def test_number_question_regex_ignores_which_people():
    assert not qa.NUM_Q_RX.search("签字会计师是哪几位") and qa.NUM_Q_RX.search("有几家子公司")
    assert not qa.COUNT_Q_RX.search("签字会计师是哪几位") and qa.COUNT_Q_RX.search("有几位独立董事")


# ---------------- 端到端（真实年报）
@real
def test_keydata_deducted_profit_current_and_prior_year(ask):
    a = ask("gree_000651", "格力剔除非经常性损益以后归母净利润多少")
    assert not a["refused"] and "30,099,760,382.99" in a["answer"]
    a = ask("zoomlion_000157", "中联重科上一年度即2023年的扣非净利润")
    assert not a["refused"] and "2,708,465,645.75" in a["answer"]


@real
def test_keydata_never_answers_eps_line_for_deducted_profit(ask):
    a = ask("conch_600585", "海螺扣除非经常性损益以后的净利润")
    assert not a["refused"] and "7,364,704" in a["answer"] and "每股" not in a["answer"]


@real
def test_production_table_by_column(ask):
    a = ask("yutong_600066", "宇通客车全年产量（生产量）是多少辆")
    assert not a["refused"] and "47,054" in a["answer"]
    a = ask("sany_600031", "三一工程机械期末库存是多少台")
    assert not a["refused"] and "23,000" in a["answer"]


@real
@pytest.mark.parametrize("slug,q", [("sany_600031", "三一泵车销量多少台"), ("yutong_600066", "宇通新能源客车的销售量"),
                                    ("yutong_600066", "宇通客车销量占比多少")])
def test_sub_product_or_ratio_questions_refused_not_total_row(ask, slug, q):
    a = ask(slug, q)
    assert a["refused"], a["answer"]


@real
def test_finance_company_deposit_by_identity(ask):
    a = ask("yutong_600066", "宇通存在关联财务公司的存款期初和期末各多少")
    assert not a["refused"] and "28.47" in a["answer"] and "28.55" in a["answer"]


@real
def test_board_secretary_not_auditor(ask):
    a = ask("zoomlion_000157", "中联重科的董秘名字")
    assert not a["refused"] and "陶兆波" in a["answer"] and "会计师" not in a["answer"]
    a = ask("conch_600585", "海螺董事会秘书叫什么")
    assert not a["refused"] and "虞" in a["answer"]


@real
def test_segment_revenue_refused(ask):
    a = ask("zoomlion_000157", "中联重科土方机械分部的营业收入")
    assert a["refused"], a["answer"]


@real
@pytest.mark.parametrize("slug,q,num", [
    ("gree_000651", "格力资产总计减去负债合计等于所有者权益吗", "141,513,694,947.97"),
    ("conch_600585", "海螺利润总额扣掉所得税费用是不是等于净利润", "7,663,200,170"),
])
def test_subtraction_balance_answers_show_numbers(ask, slug, q, num):
    a = ask(slug, q)
    assert not a["refused"] and num in a["answer"], a["answer"]


# ---------------- 防退化下限（按向量后端区分；没有 sentence_transformers 时自动用 tfidf 档）
def _embed_mode() -> str:
    from src.rag.retriever import get_embedder
    return "bge" if config.RAG_EMBED == "bge" and get_embedder() is not None else "tfidf"


# 第 6 轮后实测：BGE  dev5 23/23 P6/6 R6/6，holdout5(已看过) 28/28 P12/12 R12/12；
#              tfidf dev5 23/23 P6/6 R6/6，holdout5(已看过) 28/28 P12/12 R12/12，dev4 25/26 P8/9 R8/8。
FLOORS = {"bge": {"qa_real_dev5.json": (0.90, 0.85, 0.99), "qa_real_holdout5_lightwindy.json": (0.90, 0.85, 0.99)},
          "tfidf": {"qa_real_dev5.json": (0.85, 0.80, 0.99), "qa_real_holdout5_lightwindy.json": (0.85, 0.80, 0.99)}}


@real
@pytest.mark.parametrize("gold", ["qa_real_dev5.json", "qa_real_holdout5_lightwindy.json"])
def test_round6_sets_floor_mode_aware(gold):
    if not (config.EVAL_DIR / gold).exists():
        pytest.skip(f"缺少 {gold}")
    from src.eval_runner import eval_qa
    acc, p, r = FLOORS[_embed_mode()][gold]
    t = tempfile.mkdtemp()
    svc = PrecheckService(Database(Path(t) / "e.db"), Path(t) / "u", as_of=AS_OF)
    h = eval_qa(svc, modes=("hybrid",), gold_file=gold)["hybrid"]
    assert h["answer_accuracy"] >= acc and h["refusal"]["precision"] >= p and h["refusal"]["recall"] >= r, (gold, _embed_mode(), h["refusal"])
