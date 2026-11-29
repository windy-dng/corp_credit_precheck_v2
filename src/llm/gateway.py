"""LLM 出站脱敏网关：在任何文本发送给外部模型 API 前，对敏感信息做占位替换并统计脱敏计数。

设计原则（银行合规导向）：
1. 身份证号、18 位统一社会信用代码、11 位手机号一律替换为 [ID_n] / [CREDIT_CODE_n] / [PHONE_n]，
   且回填阶段**永不还原**（前端查看明文必须走 reveal=1 审计通道）。
2. 对公贷款申请人名称（非公开上市公司）替换为 [APPLICANT_COMPANY]，模型回答返回后再还原到应用层，
   由 API 响应脱敏层统一按接口策略脱敏展示。
3. 财务金额（含千分位与小数，如 113,900,461,797.94、5,600.00）不受任何影响，保证问答与核验准确。
"""
from __future__ import annotations

import copy
from typing import Any

from src.security.masking import CREDIT_RX, ID_RX, PHONE_RX


class OutboundMasker:
    """单次 LLM 会话级出站脱敏器：保持同一敏感值在同一会话内映射到相同占位符，避免破坏上下文指代。"""

    def __init__(self, company_name: str = "", extra_names: list[str] | None = None, mask_company: bool = True):
        self.company_name = (company_name or "").strip()
        self.mask_company = bool(mask_company and len(self.company_name) >= 2)
        self.extra_names = sorted({n.strip() for n in (extra_names or []) if n and len(n.strip()) >= 2
                                   and n.strip() != self.company_name}, key=len, reverse=True)
        self._maps: dict[str, dict[str, str]] = {"id_no": {}, "credit_code": {}, "phone": {}, "party": {}}
        self.redaction_counts: dict[str, int] = {
            "credit_code": 0, "id_no": 0, "phone": 0, "company_name": 0, "party": 0,
        }

    def _placeholder(self, kind: str, prefix: str, raw: str) -> str:
        bucket = self._maps[kind]
        if raw not in bucket:
            bucket[raw] = f"[{prefix}_{len(bucket) + 1}]"
        self.redaction_counts[kind] += 1
        return bucket[raw]

    def mask_text(self, text: str) -> str:
        if not isinstance(text, str) or not text:
            return text
        s = ID_RX.sub(lambda m: self._placeholder("id_no", "ID", m.group(0)), text)
        s = CREDIT_RX.sub(lambda m: self._placeholder("credit_code", "CREDIT_CODE", m.group(0)), s)
        s = PHONE_RX.sub(lambda m: self._placeholder("phone", "PHONE", m.group(0)), s)
        if self.mask_company and self.company_name in s:
            self.redaction_counts["company_name"] += s.count(self.company_name)
            s = s.replace(self.company_name, "[APPLICANT_COMPANY]")
        for name in self.extra_names:
            if name in s:
                ph = self._placeholder("party", "PARTY", name)
                # 精确累加所有出现次数（_placeholder 已计 1 次）
                cnt = s.count(name)
                if cnt > 1:
                    self.redaction_counts["party"] += cnt - 1
                s = s.replace(name, ph)
        return s

    def mask_obj(self, obj: Any) -> Any:
        if isinstance(obj, str):
            return self.mask_text(obj)
        if isinstance(obj, list):
            return [self.mask_obj(x) for x in obj]
        if isinstance(obj, dict):
            return {k: self.mask_obj(v) for k, v in obj.items()}
        return obj

    def mask_messages(self, messages: list[dict]) -> list[dict]:
        """深拷贝并对全部消息内容及工具调用参数做脱敏，不污染调用方原对象。"""
        out = copy.deepcopy(messages)
        for msg in out:
            if isinstance(msg.get("content"), str):
                msg["content"] = self.mask_text(msg["content"])
            elif isinstance(msg.get("content"), list):
                msg["content"] = self.mask_obj(msg["content"])
            if isinstance(msg.get("tool_calls"), list):
                for tc in msg["tool_calls"]:
                    fn = tc.get("function")
                    if isinstance(fn, dict) and isinstance(fn.get("arguments"), str):
                        fn["arguments"] = self.mask_text(fn["arguments"])
        return out

    def unmask_answer(self, text: str) -> str:
        """只还原 [APPLICANT_COMPANY]（由上游 API 脱敏层统一决定是否掩码）；
        绝不还原 [CREDIT_CODE_n] / [ID_n] / [PHONE_n]，防止敏感证件号经模型回流泄露。"""
        if not isinstance(text, str) or not text:
            return text
        if self.mask_company and "[APPLICANT_COMPANY]" in text:
            text = text.replace("[APPLICANT_COMPANY]", self.company_name)
        return text

    @property
    def any_redacted(self) -> bool:
        return any(v > 0 for v in self.redaction_counts.values())

    def snapshot_counts(self) -> dict[str, int]:
        return dict(self.redaction_counts)
