"""材料问答统一入口（4 层架构兼容门面）。

结构拆分：
- src/rag/types.py         : Citation / Answer 数据结构
- src/rag/gates.py         : Layer 1 确定性前置门控（政策/越权、公司主体、空材料、年份）
- src/rag/tools.py         : Layer 2 确定性金融工具层（Decimal 取数、24 条规则、同比/差额、证据检索）
- src/rag/llm_qa.py        : Layer 3 脱敏受控 LLM 编排器（Tool-Calling + 严格 JSON + 失败降级）
- src/rag/verifier.py      : Layer 4 确定性后置硬核验器（Fail-Closed：引用/原文/数字/单位/合规）
- src/rag/deterministic.py : 零 LLM 离线确定性基线（LLM_MODE=off 兜底与对照基线）

为保持既有测试与调用方 100% 兼容，本模块重新导出常用门控、基线与受控问答符号。
"""
from __future__ import annotations

from src.rag import deterministic as _det
from src.rag import gates as _gates
from src.rag.deterministic import *  # noqa: F401, F403
from src.rag.gates import *  # noqa: F401, F403
from src.rag.llm_qa import answer_controlled  # noqa: F401
from src.rag.tools import TOOL_SCHEMAS, ToolExecutor  # noqa: F401
from src.rag.types import Answer, Citation  # noqa: F401
from src.rag.verifier import VerificationResult, verify_llm_answer  # noqa: F401

# 显式补齐单下划线内部辅助函数（供历史第 5–9 轮单测直接引用）
for _mod in (_gates, _det):
    for _k, _v in vars(_mod).items():
        if _k.startswith("_") and not _k.startswith("__") and _k not in globals():
            globals()[_k] = _v
