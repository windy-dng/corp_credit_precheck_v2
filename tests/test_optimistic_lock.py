"""乐观锁（applications.version）：版本单调递增、过期版本 409 version_conflict 并留痕、并发写只有一个成功。"""
import threading

import pytest

from src.workflow.service import VersionConflict

BODY = {"company_name": "测试科技有限公司", "credit_code": "91330100MA2TEST01X", "amount_wan": "300",
        "term_months": 12, "guarantee_type": "信用", "apply_date": "2026-11-01"}
LIC = "=== 第1页 ===\n营业执照\n统一社会信用代码：91330100MA2TEST01X\n名称：测试科技有限公司\n营业期限：2020-01-01 至 长期\n"


def _ver(client, H, aid):
    return client.get(f"/api/applications/{aid}", headers=H).json()["version"]


def test_version_monotonic_across_operations(client, H):
    a = client.post("/api/applications", json=BODY, headers=H).json()
    aid = a["id"]
    assert a["version"] == 1
    assert client.patch(f"/api/applications/{aid}", json={"amount_wan": "350"}, headers=H).json()["version"] == 2
    m = client.post(f"/api/applications/{aid}/materials", files={"file": ("lic.txt", LIC.encode(), "text/plain")}, headers=H)
    assert m.status_code == 201 and _ver(client, H, aid) == 3
    assert client.delete(f"/api/applications/{aid}/materials/{m.json()['id']}", headers=H).status_code == 204
    assert _ver(client, H, aid) == 4
    client.post(f"/api/applications/{aid}/materials", files={"file": ("lic.txt", LIC.encode(), "text/plain")}, headers=H)
    v = _ver(client, H, aid)
    pc = client.post(f"/api/applications/{aid}/precheck", headers=H).json()
    assert pc["outcome"] == "need_supplement"
    assert _ver(client, H, aid) == v + 2          # received→auto_precheck→need_supplement 两次迁移


def test_stale_version_rejected_everywhere(client, H):
    aid = client.post("/api/applications", json=BODY, headers=H).json()["id"]
    client.patch(f"/api/applications/{aid}", json={"amount_wan": "350"}, headers=H)   # v2
    client.post(f"/api/applications/{aid}/materials", files={"file": ("lic.txt", LIC.encode(), "text/plain")}, headers=H)  # v3
    for method, url, kw in [
        ("PATCH", f"/api/applications/{aid}", {"json": {"amount_wan": "999", "expected_version": 1}}),
        ("POST", f"/api/applications/{aid}/precheck", {"json": {"expected_version": 2}}),
        ("POST", f"/api/applications/{aid}/transition", {"json": {"to": "auto_precheck", "expected_version": 1}}),
        ("POST", f"/api/applications/{aid}/materials", {"files": {"file": ("b.txt", b"=== 1 ===\nx", "text/plain")}, "data": {"expected_version": "1"}}),
        ("DELETE", f"/api/applications/{aid}?expected_version=1", {}),
    ]:
        r = client.request(method, url, headers=H, **kw)
        assert r.status_code == 409, (method, url, r.text)
        d = r.json()
        assert d["error"] == "version_conflict" and d["current_version"] == 3 and d["expected_version"] in (1, 2)
    a = client.get(f"/api/applications/{aid}", headers=H).json()
    assert a["version"] == 3 and a["status"] == "received" and a["amount_wan"] == "350.00"   # 无副作用
    audit = client.get(f"/api/applications/{aid}/audit", headers=H).json()
    assert len([x for x in audit if x["action"] == "version_conflict"]) == 5
    # 版本对得上则成功
    assert client.patch(f"/api/applications/{aid}", json={"amount_wan": "360", "expected_version": 3}, headers=H).status_code == 200


def test_precheck_returns_fresh_application_version(client, H):
    aid = client.post("/api/applications/from-sample", json={"sample": "A_huaheng"}, headers=H).json()["id"]
    v = _ver(client, H, aid)
    r = client.post(f"/api/applications/{aid}/transition", json={"to": "auto_precheck", "expected_version": v}, headers=H).json()
    assert r["application"]["status"] == "pending_review" and r["application"]["version"] == v + 2


@pytest.mark.parametrize("rep", range(5))
def test_concurrent_decisions_exactly_one_wins(svc, rep):
    aid = svc.create_from_sample("A_huaheng", "user:officer_li")["id"]
    svc.precheck(aid, "user:officer_li")
    v = svc.get_application(aid)["version"]
    barrier, out = threading.Barrier(2), []

    def worker(to):
        barrier.wait()
        try:
            out.append(("ok", to, svc.transition(aid, to, "user:approver_zhao", "并发测试", expected_version=v)))
        except VersionConflict as e:
            out.append(("conflict", to, e))

    ts = [threading.Thread(target=worker, args=(to,)) for to in ("confirmed", "rejected")]
    [t.start() for t in ts]
    [t.join() for t in ts]
    oks = [o for o in out if o[0] == "ok"]
    conflicts = [o for o in out if o[0] == "conflict"]
    assert len(oks) == 1 and len(conflicts) == 1, out
    a = svc.get_application(aid)
    assert a["status"] == oks[0][1] and a["version"] == v + 1
    assert conflicts[0][2].expected_version == v and conflicts[0][2].current_version == v + 1
    log = svc.audit_log(aid)
    decided = [x for x in log if x["action"] == "state_transition" and x["detail"]["to"] in ("confirmed", "rejected")]
    assert len(decided) == 1 and decided[0]["detail"]["to"] == oks[0][1]
    assert len([x for x in log if x["action"] == "version_conflict"]) == 1


def test_concurrent_updates_exactly_one_wins(svc):
    aid = svc.create_from_sample("A_huaheng", "user:officer_li")["id"]
    v = svc.get_application(aid)["version"]
    barrier, out = threading.Barrier(2), []

    def worker(amount):
        barrier.wait()
        try:
            svc.update_application(aid, {"amount_wan": amount}, "user:officer_li", expected_version=v)
            out.append("ok")
        except VersionConflict:
            out.append("conflict")

    ts = [threading.Thread(target=worker, args=(x,)) for x in ("111", "222")]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(out) == ["conflict", "ok"]
    assert svc.get_application(aid)["version"] == v + 1


def test_expected_version_optional_keeps_legacy_behaviour(svc):
    aid = svc.create_from_sample("A_huaheng", "user:officer_li")["id"]
    v = svc.get_application(aid)["version"]
    svc.update_application(aid, {"amount_wan": "123"}, "user:officer_li")
    svc.update_application(aid, {"amount_wan": "124"}, "user:officer_li")
    assert svc.get_application(aid)["version"] == v + 2
