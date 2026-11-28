import json
from decimal import Decimal
from pathlib import Path

import pytest

from src import config
from src.materials.parser import normalize_pdf_text, parse_amount, parse_file
from src.rules.engine import REGISTRY, catalog, run_rules
from src.materials.checklist import run_checklist
from tests.conftest import AS_OF

MAN = json.loads((config.SAMPLES_DIR / "manifest.json").read_text(encoding="utf-8"))
GOLD = json.loads((config.EVAL_DIR / "gold_samples.json").read_text(encoding="utf-8"))


def docs_of(key, fmt="txt"):
    return [(i, parse_file(p)) for i, p in enumerate(sorted((config.SAMPLES_DIR / key / fmt).glob(f"*.{fmt}")))]


def test_amount_parsing():
    assert parse_amount("(1,234.50)") == Decimal("-1234.50")
    assert parse_amount("12,000.00") == Decimal("12000.00")
    assert parse_amount("-") is None


def test_pdf_cjk_spacing_normalization():
    # 真实 pypdf 抽取残留（取自 A 样例 PDF 第 2 页）：字间插 \x00
    raw = "\x00编\x00制\x00单\x00位\x00：\x00华\x00衡\x00 \x00 \x00报\x00表"
    assert normalize_pdf_text(raw) == "编制单位：华衡  报表"
    # 另一类抽取器的 CJK 字间单空格、词间三空格
    assert normalize_pdf_text("营 业 收 入 合 计   1 8 , 6 5 0 . 0 0") == "营业收入合计 18,650.00"


def test_rule_catalog_unique_and_enough():
    ids = [r["rule_id"] for r in catalog()]
    assert len(ids) == len(set(ids)) >= 15
    assert {r.category for r in REGISTRY} == {"FIN", "RISK", "CON"}


@pytest.mark.parametrize("key", ["A_huaheng", "B_jianglan", "C_ruifeng", "D_jiahe"])
@pytest.mark.parametrize("fmt", ["txt", "pdf"])
def test_sample_gold(key, fmt):
    docs = docs_of(key, fmt)
    hits = sorted(f"{r.rule_id}@{r.scope}" for r in run_rules(MAN[key], docs) if r.status == "hit")
    assert hits == sorted(GOLD[key]["rule_hits"])
    chk = sorted(f"{c.item_id}:{c.status}" for c in run_checklist(MAN[key], docs, as_of=AS_OF) if c.status in ("missing", "invalid"))
    assert chk == sorted(GOLD[key]["checklist_issues"])


def test_hit_has_evidence_with_page():
    docs = docs_of("B_jianglan", "pdf")
    r = next(r for r in run_rules(MAN["B_jianglan"], docs) if r.rule_id == "FIN-001" and r.status == "hit")
    assert r.calc["diff"] == "-120.00"
    assert all(e.page == 2 for e in r.evidence)
    assert {e.field for e in r.evidence} == {"资产总计", "负债合计", "所有者权益合计"}


def test_tolerance_boundary():
    """差额恰为 0.01 不命中，0.02 命中（Decimal 精确比较，无浮点误差）。"""
    from src.eval_runner import eval_mutations
    rep = eval_mutations()
    assert rep["rules"]["fp"] == 0 and rep["rules"]["fn"] == 0, rep["failures"]
    assert rep["checklist"]["fp"] == 0 and rep["checklist"]["fn"] == 0, rep["failures"]


def test_rule_exception_isolated(monkeypatch):
    from src.rules import engine
    bad = engine.RuleDef("X-999", "bad", "FIN", "high", "", lambda r, c: 1 / 0)
    monkeypatch.setattr(engine, "REGISTRY", engine.REGISTRY + [bad])
    out = engine.run_rules(MAN["A_huaheng"], docs_of("A_huaheng"))
    x = [r for r in out if r.rule_id == "X-999"][0]
    assert x.status == "skipped" and "ZeroDivisionError" in x.message


def test_checklist_conditions():
    docs = [d for d in docs_of("A_huaheng") if d[1].doc_type not in ("board_resolution", "guarantee_letter")]
    app = dict(MAN["A_huaheng"], amount_wan="900.00", guarantee_type="信用")
    st = {c.item_id: c.status for c in run_checklist(app, docs, as_of=AS_OF)}
    assert st["DOC-BRD"] == "not_required" and st["DOC-GUA"] == "not_required"
