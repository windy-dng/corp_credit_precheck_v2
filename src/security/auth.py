"""认证与权限：JWT 登录 + 口令哈希 + 角色（客户经理 / 审批岗）+ 行级归属（防水平越权）。

- 身份：POST /api/auth/login 用户名口令换取短期 JWT（HS256），之后请求头 Authorization: Bearer <jwt>。
- 口令：PBKDF2-HMAC-SHA256（标准库）加盐哈希入库，不存明文。演示账号口令见 DEMO_PASSWORDS，仅本地演示用。
- 纵向权限：PERMISSIONS 定义每个动作允许的角色；审批类状态迁移在 service 层二次校验。
- 横向权限：客户经理只能操作自己创建的申请单（service.check_access），越权 403 并写 permission_denied（reason=owner_mismatch）。
"""
from __future__ import annotations

import hashlib
import hmac
import os
import time
import uuid

import jwt

from src import config

OFFICER, APPROVER = "客户经理", "审批岗"
ROLES = (OFFICER, APPROVER)


# ---------------------------------------------------------------- 口令哈希
def hash_password(password: str, salt: bytes | None = None, iterations: int = 120_000) -> str:
    salt = salt if salt is not None else os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"pbkdf2_sha256${iterations}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored_hash: str | None) -> bool:
    if not stored_hash:
        return False
    try:
        algo, it, salt_hex, dk_hex = stored_hash.split("$")
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), int(it))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(dk.hex(), dk_hex)


# ---------------------------------------------------------------- JWT
class AuthError(Exception):
    pass


def create_access_token(username: str, role: str, expires_minutes: int | None = None) -> tuple[str, int]:
    minutes = config.JWT_EXPIRE_MINUTES if expires_minutes is None else expires_minutes
    now = int(time.time())
    exp = now + minutes * 60
    payload = {"sub": username, "role": role, "iat": now, "exp": exp, "jti": uuid.uuid4().hex}
    return jwt.encode(payload, config.JWT_SECRET, algorithm=config.JWT_ALGORITHM), minutes * 60


def decode_access_token(token: str) -> dict:
    try:
        return jwt.decode(token, config.JWT_SECRET, algorithms=[config.JWT_ALGORITHM], options={"require": ["exp", "sub"]})
    except jwt.PyJWTError as e:
        raise AuthError(f"令牌无效或已过期：{type(e).__name__}") from e


# ---------------------------------------------------------------- 演示账号（仅本地演示；口令不入库明文）
DEMO_PASSWORDS = {
    "user:officer_li": "officer123",
    "user:officer_wang": "officer123",
    "user:approver_zhao": "approver123",
}
_DEMO_META = [  # (username, 显示名, 角色)
    ("user:officer_li", "李（客户经理）", OFFICER),
    ("user:officer_wang", "王（客户经理）", OFFICER),
    ("user:approver_zhao", "赵（审批岗）", APPROVER),
    ("user:eval_bot", "离线评测脚本", OFFICER),   # 只供 eval_runner 在进程内调用，无口令，不能经 API 登录
]


def demo_users() -> list[tuple]:
    """(username, display_name, role, password_hash|None)；每次调用现算哈希，只在建库时调用。"""
    return [(u, d, r, hash_password(DEMO_PASSWORDS[u]) if u in DEMO_PASSWORDS else None) for u, d, r in _DEMO_META]


PERMISSIONS = {
    "application.create": {OFFICER},
    "application.update": {OFFICER},
    "application.delete": {OFFICER},
    "material.upload": {OFFICER},
    "material.delete": {OFFICER},
    "precheck.run": {OFFICER},
    "review.decide": {APPROVER},          # pending_review → confirmed / rejected / need_supplement；need_supplement → rejected
    "application.read": {OFFICER, APPROVER},
    "material.read": {OFFICER, APPROVER},
    "qa.ask": {OFFICER, APPROVER},
    "audit.read": {OFFICER, APPROVER},
    "sensitive.reveal": {OFFICER, APPROVER},
    "analytics.read": {APPROVER},
}

# 需要审批岗的状态迁移（from, to）
DECISION_TRANSITIONS = {("pending_review", "confirmed"), ("pending_review", "rejected"),
                        ("pending_review", "need_supplement"), ("need_supplement", "rejected")}


class Forbidden(Exception):
    def __init__(self, actor: str, role: str | None, action: str, msg: str = "", reason_code: str = "role_forbidden"):
        self.actor, self.role, self.action, self.reason_code = actor, role, action, reason_code
        super().__init__(msg or f"{actor}（{role or '未登记角色'}）无权执行 {action}")


def allowed(role: str | None, action: str) -> bool:
    return role in PERMISSIONS.get(action, set())
