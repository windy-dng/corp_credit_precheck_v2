"""受控大模型出站脱敏网关与 OpenAI 兼容客户端（默认关闭，仅显式配置 LLM_MODE=openai_compat 时启用）。"""
from src.llm.client import LLMError, LLMResult, OpenAICompatClient, get_llm_client
from src.llm.gateway import OutboundMasker

__all__ = ["OutboundMasker", "OpenAICompatClient", "LLMResult", "LLMError", "get_llm_client"]
