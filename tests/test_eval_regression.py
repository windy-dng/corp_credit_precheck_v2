"""评测回归门槛：低于门槛即测试失败（防止改代码时悄悄退化）。"""
import tempfile
from pathlib import Path

from src.db.database import Database
from src.eval_runner import AS_OF, eval_qa, eval_samples
from src.workflow.service import PrecheckService


def _svc():
    t = tempfile.mkdtemp()
    return PrecheckService(Database(Path(t) / "e.db"), Path(t) / "u", as_of=AS_OF)


def test_samples_e2e():
    r = eval_samples(_svc())
    assert r["outcome_accuracy"] == 1.0
    assert r["rule_hits"]["f1"] == 1.0 and r["checklist"]["f1"] == 1.0


def test_qa_dev_set_thresholds():
    r = eval_qa(_svc(), modes=("hybrid",))["hybrid"]
    assert r["answer_accuracy"] >= 0.9 and r["citation_hit@1"] >= 0.9
    assert r["refusal"]["recall"] >= 0.9   # 应拒答的必须拒


def test_qa_holdout_floor():
    """留出集只设下限（防退化），不对其调参。"""
    r = eval_qa(_svc(), modes=("hybrid",), gold_file="qa_holdout.json")["hybrid"]
    assert r["answer_accuracy"] >= 0.7 and r["refusal"]["recall"] >= 0.8
