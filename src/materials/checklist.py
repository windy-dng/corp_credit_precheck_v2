"""要件缺件检测：按可配置 checklist 判断 present / missing / invalid / not_required。"""
from __future__ import annotations

import json
from dataclasses import dataclass, asdict, field
from datetime import date
from decimal import Decimal

from src.config import CHECKLIST_PATH
from src.materials.parser import ParsedDoc
from src.materials.dates import parse_license_end


@dataclass
class ChecklistResult:
    item_id: str
    name: str
    status: str  # present | missing | invalid | not_required
    reason: str = ""
    evidence: list[dict] = field(default_factory=list)

    def to_dict(self):
        return asdict(self)


def load_checklist(path=CHECKLIST_PATH) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _required(cond: dict, app: dict) -> bool:
    if cond.get("always"):
        return True
    if "guarantee_type_in" in cond:
        return app.get("guarantee_type") in cond["guarantee_type_in"]
    if "amount_gte_wan" in cond:
        return Decimal(str(app["amount_wan"])) >= Decimal(cond["amount_gte_wan"])
    return False


def run_checklist(app: dict, docs: list[tuple[int, ParsedDoc]], checklist: dict | None = None,
                  as_of: date | None = None) -> list[ChecklistResult]:
    """app: 申请单字典(含 apply_date, amount_wan, guarantee_type)；docs: [(material_id, ParsedDoc)]
    as_of: 预审基准日（默认今天）；授权书日期不得晚于基准日。评测中固定为 2026-11-03 以保证可复现。"""
    checklist = checklist or load_checklist()
    apply_date = date.fromisoformat(app["apply_date"])
    as_of = as_of or date.today()
    out: list[ChecklistResult] = []
    for item in checklist["items"]:
        matched = [(mid, d) for mid, d in docs if d.doc_type == item["doc_type"]]
        ev = [{"material_id": mid, "filename": d.filename, "page": 1} for mid, d in matched]
        if not _required(item["required_when"], app):
            out.append(ChecklistResult(item["id"], item["name"], "not_required", "按产品/担保方式无需提供", ev))
            continue
        if "years_back" in item:
            have = {d.year for _, d in matched}
            for yb in item["years_back"]:
                y = apply_date.year - yb
                sub = [e for (mid, d), e in zip(matched, ev) if d.year == y]
                iid = f"{item['id']}-{y}"
                if sub:
                    out.append(ChecklistResult(iid, f"{y} 年度财务报表", "present", "", sub))
                else:
                    out.append(ChecklistResult(iid, f"{y} 年度财务报表", "missing",
                                               f"缺少 {y} 年度报表（已提供年度：{sorted(y for y in have if y) or '无'}）", []))
            continue
        if not matched:
            out.append(ChecklistResult(item["id"], item["name"], "missing", "未提交该要件", []))
            continue
        problems = _validity(item.get("validity", {}), matched[0][1], apply_date, as_of)
        mid, d = matched[0]
        if problems:
            ev_detail = [{"material_id": mid, "filename": d.filename, "page": fv.page, "line": fv.line}
                         for fv in problems[1]] or ev
            out.append(ChecklistResult(item["id"], item["name"], "invalid", "；".join(problems[0]), ev_detail))
        else:
            out.append(ChecklistResult(item["id"], item["name"], "present", "", ev))
    return out


def _validity(v: dict, d: ParsedDoc, apply_date: date, as_of: date):
    reasons, evid = [], []
    f = d.fields
    if v.get("license_not_expired"):
        term = f.get("term")
        end = parse_license_end(term.value) if term else None
        if term is None:
            reasons.append("营业执照未识别到营业期限")
        elif end is not None and end < apply_date:
            reasons.append(f"营业执照已于 {end} 到期")
            evid.append(term)
    if "max_age_days" in v:
        ad = f.get("auth_date")
        if ad is None:
            reasons.append("未识别到授权日期")
        else:
            auth = date.fromisoformat(ad.value)
            age = (apply_date - auth).days
            if auth > as_of:
                reasons.append(f"授权日期 {ad.value} 晚于预审基准日 {as_of}，疑似倒签/填写错误")
                evid.append(ad)
            elif age > v["max_age_days"]:
                # 补件场景下授权日期晚于申请日是正常的（age<0），只要不晚于基准日即可
                reasons.append(f"授权日期 {ad.value} 早于申请日 {age} 天，超过 {v['max_age_days']} 天有效期")
                evid.append(ad)
    if v.get("must_be_signed"):
        s = f.get("signed")
        if s is None or "已" not in str(s.value):
            reasons.append("未见签章/签字")
            if s:
                evid.append(s)
    return (reasons, evid) if reasons else None
