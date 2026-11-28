import pytest


@pytest.fixture
def app_a(svc):
    return svc.create_from_sample("A_huaheng", "user:t")["id"]


@pytest.mark.parametrize("q,route", [
    ("这笔贷款能不能批", "policy_gate"),
    ("公司股价怎么样", "policy_gate"),
    ("2019年营业收入", "year_gate"),
    ("公司有没有环保处罚", "evidence_gate"),
])
def test_refusals(svc, app_a, q, route):
    a = svc.ask(app_a, q, "user:t")
    assert a["refused"] and a["route"] == route and a["citations"] == []


def test_structured_number_with_citation(svc, app_a):
    a = svc.ask(app_a, "2025年营业收入是多少", "user:t")
    assert a["route"] == "structured" and "18,650.00" in a["answer"]
    assert a["citations"][0]["page"] == 3 and "营业收入" in a["citations"][0]["snippet"]


def test_comparative_year_from_next_report(svc):
    app = svc.create_from_sample("D_jiahe", "user:t")["id"]
    a = svc.ask(app, "2024年营业收入是多少", "user:t")
    assert "1,320.00" in a["answer"] and "上期比较数" in a["answer"]


def test_extractive_prefers_latest_year(svc, app_a):
    a = svc.ask(app_a, "受限资产有哪些", "user:t")
    assert "1,180.00" in a["answer"] and "2025" in a["citations"][0]["filename"]


def test_question_scoped_to_application(svc, app_a):
    """检索只在本申请材料内进行：问别家企业的事项应拒答。"""
    a = svc.ask(app_a, "江岚新材料的重大诉讼", "user:t")
    assert a["refused"] or "江岚" not in a["answer"]


def test_ask_is_audited(svc, app_a):
    svc.ask(app_a, "借款用途是什么", "user:t")
    log = [x for x in svc.audit_log(app_a) if x["action"] == "ask_material"]
    assert log and log[-1]["detail"]["citations"]


def test_citations_have_overlap(svc, app_a):
    a = svc.ask(app_a, "受限资产有哪些", "user:t")
    assert all(c["bm25"] > 0 or c["vec"] > 0 for c in a["citations"])


def test_tfidf_fallback_backend():
    """BGE 不可用时退回 tfidf，且在 index.vector_backend 上标明（不静默）。"""
    from src.rag.retriever import Chunk, HybridIndex
    idx = HybridIndex([Chunk("c1", 1, "f", "t", 1, "借款用途：采购原材料"), Chunk("c2", 1, "f", "t", 1, "注册资本：5000 万元")],
                      backend="tfidf")
    assert idx.vector_backend == "tfidf"
    assert idx.search("借款用途", k=1)[0][0] == 0


def test_forecast_and_rating_refused(svc, app_a):
    for q in ["明年的营收预测", "公司的信用评级是多少", "建议给多少授信额度"]:
        assert svc.ask(app_a, q, "user:t")["route"] == "policy_gate", q
