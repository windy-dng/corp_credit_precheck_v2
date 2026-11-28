"""申请单状态机。非法迁移抛 IllegalTransition（API 返回 409）。

received ──precheck──▶ auto_precheck ──(有缺件/高危勾稽)──▶ need_supplement ──补件后再预审──▶ auto_precheck
                                     └─(无阻断项)────────▶ pending_review ──人工──▶ confirmed / rejected
pending_review ──人工退回──▶ need_supplement
"""
from __future__ import annotations

from enum import Enum


class Status(str, Enum):
    RECEIVED = "received"
    AUTO_PRECHECK = "auto_precheck"
    NEED_SUPPLEMENT = "need_supplement"
    PENDING_REVIEW = "pending_review"
    CONFIRMED = "confirmed"
    REJECTED = "rejected"


LABELS = {
    Status.RECEIVED: "已收单", Status.AUTO_PRECHECK: "自动预审中", Status.NEED_SUPPLEMENT: "待补件",
    Status.PENDING_REVIEW: "待人工确认", Status.CONFIRMED: "预审确认通过", Status.REJECTED: "预审退回(终止)",
}

# (from, to) -> 允许的触发方：system | user
TRANSITIONS: dict[tuple[Status, Status], set[str]] = {
    (Status.RECEIVED, Status.AUTO_PRECHECK): {"system", "user"},
    (Status.NEED_SUPPLEMENT, Status.AUTO_PRECHECK): {"system", "user"},
    (Status.AUTO_PRECHECK, Status.NEED_SUPPLEMENT): {"system"},
    (Status.AUTO_PRECHECK, Status.PENDING_REVIEW): {"system"},
    (Status.PENDING_REVIEW, Status.CONFIRMED): {"user"},
    (Status.PENDING_REVIEW, Status.REJECTED): {"user"},
    (Status.PENDING_REVIEW, Status.NEED_SUPPLEMENT): {"user"},
    (Status.NEED_SUPPLEMENT, Status.REJECTED): {"user"},
}
TERMINAL = {Status.CONFIRMED, Status.REJECTED}
EDITABLE = {Status.RECEIVED, Status.NEED_SUPPLEMENT}   # 可改申请要素/增删材料的状态


class IllegalTransition(Exception):
    pass


def actor_kind(actor: str) -> str:
    return "system" if actor == "system" else "user"


def check_transition(cur: str, to: str, actor: str) -> None:
    try:
        c, t = Status(cur), Status(to)
    except ValueError as e:
        raise IllegalTransition(f"未知状态：{e}") from e
    allowed = TRANSITIONS.get((c, t))
    if allowed is None:
        nxt = sorted(b.value for (a, b) in TRANSITIONS if a == c)
        raise IllegalTransition(f"非法迁移 {c.value} → {t.value}；当前状态允许：{nxt or '无（终态）'}")
    if actor_kind(actor) not in allowed:
        raise IllegalTransition(f"{c.value} → {t.value} 只能由 {sorted(allowed)} 触发，当前操作人为 {actor}")


def allowed_next(cur: str, actor: str = "user:any") -> list[str]:
    c = Status(cur)
    return sorted(b.value for (a, b), who in TRANSITIONS.items() if a == c and actor_kind(actor) in who)
