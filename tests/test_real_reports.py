"""真实公开年报（评测范围为 role=dev/validation 的 6 家；holdout_pool 只入库，不进入本文件的勾稽评测）：零误报 / 篡改检出 / 问答回归下限。

公开年报不是贷款申请材料；这里验证的是解析与勾稽规则在真实版式上的表现。
下限取自最终一次实测（见 artifacts/eval_report.md），只用于防退化，不是调参目标。
"""
import tempfile
from pathlib import Path

import pytest

from src import config
from src.db.database import Database
from src.eval_runner import AS_OF, eval_qa, eval_real_mutations, eval_real_untampered
from src.workflow.service import PrecheckService

pytestmark = pytest.mark.skipif(not (config.REAL_DIR / "SOURCES.md").exists(), reason="缺少 data/real")


def _svc():
    t = tempfile.mkdtemp()
    return PrecheckService(Database(Path(t) / "e.db"), Path(t) / "u", as_of=AS_OF)


def test_untampered_zero_false_positive():
    r = eval_real_untampered()
    assert r["companies"] == 6 and r["fin_rule_results_evaluated"] >= 60
    assert r["fin_false_positives"] == 0
    same, total = map(int, r["pdf_txt_parity"].split("/"))
    assert same == total


def test_tampered_detection_rate_and_controls():
    r = eval_real_mutations()
    assert r["detection_rate"] >= 0.90
    ok, n = map(int, r["controls_clean"].split("/"))
    assert ok == n


def test_real_dev_sets_floor():
    svc = _svc()
    for f in ("qa_real_dev.json", "qa_real_dev2.json", "qa_real_dev3.json"):
        h = eval_qa(svc, modes=("hybrid",), gold_file=f)["hybrid"]
        assert h["answer_accuracy"] >= 0.95 and h["refusal"]["recall"] >= 0.95, f


def test_real_holdout2_floor():
    """留出集 2 自第 4 轮起已看过（第 3 轮后逐题错例被用于归纳错误类）。第 4 轮后实测 42/42、P 18/18、R 18/18；
    这里只设防退化下限。"""
    h = eval_qa(_svc(), modes=("hybrid",), gold_file="qa_real_holdout2.json")["hybrid"]
    assert h["answer_accuracy"] >= 0.95 and h["refusal"]["precision"] >= 0.95 and h["refusal"]["recall"] >= 0.95


def test_rule_route_and_policy_on_real_report():
    svc = _svc()
    aid = svc.create_from_real("gree_000651", "user:eval_bot")["id"]
    a = svc.ask(aid, "格力资产负债表是否平衡", "user:eval_bot")
    assert a["route"] == "rule_check" and a["answer"].startswith("勾稽通过") and "FIN-001" in a["answer"]
    assert a["citations"] and a["citations"][0]["page"] in (111, 112)
    # 「信用评级」不能被「信用代码」凑答（F-11 / 旧 H09）
    a = svc.ask(aid, "格力的主体信用评级是多少", "user:eval_bot")
    assert a["refused"] and a["route"] == "policy_gate"
    # 结构化直取：同时给万元与原表数字（原单位）
    a = svc.ask(aid, "格力2024年末固定资产是多少", "user:eval_bot")
    assert a["route"] == "structured" and "3,699,616.89 万元" in a["answer"] and "36,996,168,856.84 元" in a["answer"]
    # 口语改写
    a = svc.ask(aid, "格力每年交多少所得税", "user:eval_bot")
    assert a["route"] == "structured" and "所得税费用" in a["answer"]


# ---- 第 4 轮：按错误类写的通用测试（问法均为新写，不取自任何留出集）
import re  # noqa: E402
from src.rag.qa import ABBREV, POLICY_PATTERNS, is_rule_question, match_field  # noqa: E402


def policy_gate(q):
    return next((why for pat, why in POLICY_PATTERNS if re.search(pat, q)), None)


@pytest.mark.parametrize("q", ["资产合计等不等于负债和权益合计", "负债加上所有者权益是不是等于总资产",
                               "现金流量表期初加净增加额能对上期末吗", "报表平不平", "资产负债两边对得上吗",
                               "利润表里利润总额扣掉所得税后跟净利润一致吗"])
def test_colloquial_balance_check_is_rule_question(q):
    assert is_rule_question(q)


@pytest.mark.parametrize("q", ["营业收入是多少", "存货等原材料有哪些", "平均每人多少工资", "这家公司一样有担保吗"])
def test_non_balance_questions_not_rule(q):
    assert not is_rule_question(q)


def test_match_field_alias_and_fuzzy():
    fields = {"短期借款", "长期借款", "应收账款", "其他应收款", "应收票据", "存货", "期末现金及现金等价物余额",
              "现金及现金等价物净增加额", "筹资活动产生的现金流量净额", "筹资活动现金流出小计", "营业收入"}
    assert match_field("短借有多少", fields)[0] == "短期借款"
    assert match_field("应收还有多少没收回来", fields)[0] == "应收账款"
    assert match_field("其他应收款多少", fields)[0] == "其他应收款"          # 完整科目名优先于简称
    assert match_field("应收票据多少", fields)[0] == "应收票据"
    assert match_field("年底手上现金及现金等价物多少", fields)[0] == "期末现金及现金等价物余额"
    assert match_field("筹资活动现金流量净额", fields)[0] == "筹资活动产生的现金流量净额"
    assert match_field("员工有多少人", fields)[0] is None
    assert all(canon for _, canon in ABBREV)


@pytest.mark.parametrize("q", ["这票值不值得投资", "现在抄底划算吗", "能不能建仓", "值得长期持有吗"])
def test_investment_intent_refused(q):
    assert policy_gate(q) is not None


def test_real_alias_and_modifier_routes():
    svc = _svc()
    aid = svc.create_from_real("gree_000651", "user:eval_bot")["id"]
    a = svc.ask(aid, "格力短借有多少", "user:eval_bot")
    assert a["route"] == "structured" and "短期借款" in a["answer"]
    a = svc.ask(aid, "格力资产等不等于负债加权益", "user:eval_bot")
    assert a["route"] == "rule_check" and "FIN-001" in a["answer"]
    a = svc.ask(aid, "格力的存货跌价准备是多少", "user:eval_bot")   # 跌价准备是限定词，不能直取「存货」
    assert a["route"] != "structured" or "跌价" in a["answer"]
    a = svc.ask(aid, "格力海外收入多少", "user:eval_bot")           # 分地区限定词，不能直取合并营业收入
    assert a["route"] != "structured"
    a = svc.ask(aid, "格力的子公司一共有几家", "user:eval_bot")       # 节选不含该数 → 拒答而不是抽标题
    assert a["refused"]


def test_single_set_cli_checks_sha(tmp_path):
    from src.eval_runner import run_single
    p = tmp_path / "x.json"
    p.write_text('{"items": []}', encoding="utf-8")
    assert run_single(str(p), "0" * 64) == 2
    assert run_single(str(p), None) == 2      # 无期望值也拒绝


def test_catl_and_luxshare_total_and_fin001():
    from src.eval_runner import REAL_APP, _real_metas
    from src.materials.parser import parse_file
    from src.rules.engine import run_rules

    metas = _real_metas()
    for slug in ("catl_300750", "luxshare_002475"):
        m = metas[slug]
        doc = parse_file(config.REAL_DIR / slug / m["excerpt_pdf"])
        assert "负债和所有者权益总计" in doc.statement.get("cur", {}), slug
        res = run_rules(dict(REAL_APP, company_name=m["name"]), [(1, doc)])
        fin001 = [r for r in res if r.rule_id == "FIN-001"]
        assert fin001 and fin001[0].status == "pass", (slug, fin001)


def test_shunfeng_keydata_unit_thousand_yuan():
    svc = _svc()
    aid = svc.create_from_real("shunfeng_002352", "user:eval_bot")["id"]
    a = svc.ask(aid, "顺丰扣非归母净利润是多少", "user:eval_bot")
    assert not a["refused"] and a["route"] == "keydata", a
    assert "千元" in a["answer"] and "万元" not in a["answer"], a["answer"]
    assert "9,145,506" in a["answer"], a["answer"]


def test_expanded_15_real_reports_zero_false_positive():
    standard_15 = {
        "conch_600585", "gree_000651", "sany_600031", "vanke_000002", "yutong_600066", "zoomlion_000157",
        "catl_300750", "crrc_601766", "haitian_603288", "hengrui_600276", "hikvision_002415",
        "mindray_300760", "muyuan_002714", "wanhua_600309", "yili_600887",
    }
    r = eval_real_untampered(roles=None, slugs=standard_15)
    assert r["companies"] == 15
    assert r["fin_false_positives"] == 0, [x for x in r["rows"] if x["fin_hits"]]
    assert r["fin_rule_results_evaluated"] >= 100
