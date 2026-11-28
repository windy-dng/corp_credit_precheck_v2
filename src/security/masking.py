"""敏感信息脱敏：统一社会信用代码 / 身份证号 / 手机号 / 客户名。

用在三处：① API 响应（默认脱敏；明文须 reveal=1 且写审计）② 审计日志落库前 ③ 应用日志（logging.Filter）。
材料原文里的数字金额不受影响：正则都要求前后不是字母数字，金额带千分位逗号，不会被当成证件号。
"""
from __future__ import annotations

import logging
import re

ID_RX = re.compile(r"(?<![0-9A-Za-z])(\d{6})(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}([\dXx])(?![0-9A-Za-z])")
CREDIT_RX = re.compile(r"(?<![0-9A-Za-z])([0-9A-HJ-NP-RTUW-Y]{2}\d{2})[0-9A-Z]{10}([0-9A-Z]{4})(?![0-9A-Za-z])")
PHONE_RX = re.compile(r"(?<!\d)(1[3-9]\d)\d{4}(\d{4})(?!\d)")
ORG_SUFFIX = re.compile(r"(股份有限公司|有限责任公司|有限公司|集团|公司)$")


def mask_credit_code(code: str) -> str:
    code = (code or "").strip()
    return code[:4] + "*" * 10 + code[-4:] if len(code) == 18 else ("*" * len(code))


def mask_phone(p: str) -> str:
    return PHONE_RX.sub(lambda m: f"{m.group(1)}****{m.group(2)}", p)


def mask_name(name: str) -> str:
    """客户名：企业保留前 2 字 + 组织形式后缀（华衡**有限公司）；个人保留姓（张*）。"""
    name = (name or "").strip()
    if not name:
        return name
    m = ORG_SUFFIX.search(name)
    if m:
        body = name[:m.start()]
        return body[:2] + "*" * max(len(body) - 2, 2) + m.group(1)
    return name[0] + "*" * max(len(name) - 1, 1)


def mask_text(s: str, names: list[str] | None = None) -> str:
    if not isinstance(s, str) or not s:
        return s
    s = ID_RX.sub(lambda m: f"{m.group(1)}***********{m.group(2)}", s)   # 6 + 11 个 * + 校验位 = 18 位
    s = CREDIT_RX.sub(lambda m: f"{m.group(1)}**********{m.group(2)}", s)
    s = mask_phone(s)
    for n in names or []:
        if n and len(n) >= 2:
            s = s.replace(n, mask_name(n))
    return s


SENSITIVE_KEYS = {"company_name": mask_name, "credit_code": mask_credit_code, "phone": mask_phone,
                  "id_no": lambda v: mask_text(v)}


def mask_obj(obj, names: list[str] | None = None):
    """递归脱敏：已知敏感键按字段规则处理，其余字符串按正则 + 已知客户名替换。"""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if k in SENSITIVE_KEYS and isinstance(v, str):
                out[k] = SENSITIVE_KEYS[k](v)
            else:
                out[k] = mask_obj(v, names)
        return out
    if isinstance(obj, list):
        return [mask_obj(x, names) for x in obj]
    if isinstance(obj, str):
        return mask_text(obj, names)
    return obj


class MaskingFilter(logging.Filter):
    """挂到 handler 上：日志里出现的证件号/信用代码/手机号一律脱敏后再输出。"""

    def filter(self, record: logging.LogRecord) -> bool:
        # 逐个脱敏 msg 与 args，保留 args 结构（uvicorn.access 的 formatter 依赖 args 元组按位取值）
        if isinstance(record.msg, str):
            record.msg = mask_text(record.msg)
        if isinstance(record.args, tuple):
            record.args = tuple(mask_text(a) if isinstance(a, str) else a for a in record.args)
        elif isinstance(record.args, dict):
            record.args = {k: mask_text(v) if isinstance(v, str) else v for k, v in record.args.items()}
        return True
