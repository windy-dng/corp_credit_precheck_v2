import json
import shutil
from pathlib import Path

import pytest

from scripts.eval_blind_v2 import _load_blind_metas, verify_freeze_manifest, verify_qa_sha256
from scripts.fetch_blind_v2_reports import select_cninfo_announcement


ROOT = Path(__file__).resolve().parents[1]
MANIFEST = Path("artifacts/FREEZE_MANIFEST.md")


def test_verify_freeze_manifest_passes_on_repo_and_detects_tamper(tmp_path):
    passed, checked = verify_freeze_manifest(ROOT / MANIFEST, ROOT)
    assert passed, checked
    assert len(checked) >= 30

    for relative_path in (MANIFEST, *checked):
        copy = tmp_path / relative_path
        copy.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / relative_path, copy)

    tampered = tmp_path / "config/checklist.json"
    tampered.write_bytes(b"!" + tampered.read_bytes()[1:])

    passed, mismatches = verify_freeze_manifest(tmp_path / MANIFEST, tmp_path)
    assert not passed
    assert any("config/checklist.json" in mismatch for mismatch in mismatches)


def test_select_cninfo_announcement_prefers_full_annual_report():
    old = {
        "announcementTitle": "比亚迪2024年度报告",
        "announcementTime": 100,
        "adjunctUrl": "old.PDF",
    }
    updated = {
        "announcementTitle": " 比亚迪2024年年度报告（更新后） ",
        "announcementTime": 200,
        "adjunctUrl": "updated.pdf",
    }
    excluded = [
        {
            "announcementTitle": f"比亚迪2024年年度报告{suffix}",
            "announcementTime": 300,
            "adjunctUrl": "excluded.PDF",
        }
        for suffix in ("摘要", "（英文版）", "（社会责任报告）", "更正公告")
    ]

    assert select_cninfo_announcement(excluded) is None
    assert select_cninfo_announcement([old, updated, *excluded]) == updated

    zijin = {
        "announcementTitle": "紫金矿业集团股份有限公司2024年年报报告",
        "announcementTime": 200,
        "adjunctUrl": "zijin.pdf",
    }
    assert select_cninfo_announcement([zijin]) == zijin


def test_blind_report_metadata_resolves_app_identity(tmp_path, svc):
    blind_dir = tmp_path / "real_blind_v2"
    report_dir = blind_dir / "zijin"
    report_dir.mkdir(parents=True)
    meta = {"name": "紫金矿业集团股份有限公司", "short": "紫金矿业", "code": "601899"}
    (report_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")

    blind_metas = _load_blind_metas(blind_dir)
    assert blind_metas == {"zijin": meta}
    svc.real_reports = lambda: blind_metas

    assert svc._app_identity({"company_name": meta["name"]}) == (meta["name"], meta["short"], meta["code"])


def test_eval_blind_v2_rejects_bad_qa_sha256(tmp_path):
    qa_path = tmp_path / "qa_blind_v2.json"
    qa_path.write_text("[]", encoding="utf-8")

    with pytest.raises(SystemExit) as missing:
        verify_qa_sha256(qa_path)
    assert missing.value.code == 2

    qa_path.with_suffix(".sha256").write_text("0" * 64, encoding="utf-8")
    with pytest.raises(SystemExit) as mismatched:
        verify_qa_sha256(qa_path)
    assert mismatched.value.code == 2
