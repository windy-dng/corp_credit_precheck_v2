"""标准 OpenAI 兼容协议 HTTP 客户端（基于 httpx，零额外 SDK 依赖）。

兼容：DeepSeek（deepseek-chat）、阿里云百炼（qwen-plus）、本机私有化 Ollama / vLLM。
所有外发请求强制经过 OutboundMasker 脱敏；异常统一包装为 LLMError，绝不在异常或日志中打印 API Key。
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field

import httpx

from src import config
from src.llm.gateway import OutboundMasker


class LLMError(Exception):
    """模型调用失败（网络、超时、鉴权或响应格式错误）。"""


@dataclass
class LLMResult:
    content: str
    tool_calls: list[dict] = field(default_factory=list)
    model: str = ""
    requested_model: str = ""
    served_model: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    latency_ms: int = 0
    redaction_counts: dict[str, int] = field(default_factory=dict)
    prompt_version: str = config.LLM_PROMPT_VERSION


class OpenAICompatClient:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        timeout_sec: float = 25.0,
        prompt_version: str = config.LLM_PROMPT_VERSION,
        transport: httpx.BaseTransport | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout_sec = timeout_sec
        self.prompt_version = prompt_version
        self._transport = transport

    def chat(
        self,
        messages: list[dict],
        *,
        tools: list[dict] | None = None,
        json_mode: bool = False,
        masker: OutboundMasker | None = None,
        temperature: float = 0.0,
        max_tokens: int = 1024,
    ) -> LLMResult:
        eff_masker = masker or OutboundMasker(mask_company=False)
        before_counts = eff_masker.snapshot_counts()
        safe_messages = eff_masker.mask_messages(messages)
        after_counts = eff_masker.snapshot_counts()
        delta_counts = {k: after_counts[k] - before_counts.get(k, 0) for k in after_counts}

        payload: dict = {
            "model": self.model,
            "messages": safe_messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        elif json_mode:
            payload["response_format"] = {"type": "json_object"}

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        url = f"{self.base_url}/chat/completions"
        t0 = time.perf_counter()
        try:
            with httpx.Client(timeout=self.timeout_sec, transport=self._transport) as client:
                resp = client.post(url, headers=headers, json=payload)
        except httpx.TimeoutException as e:
            raise LLMError(f"LLM 请求超时（>{self.timeout_sec}s）") from e
        except httpx.HTTPError as e:
            raise LLMError(f"LLM 网络请求失败：{type(e).__name__}") from e
        latency_ms = int((time.perf_counter() - t0) * 1000)

        if resp.status_code >= 400:
            # 截断且绝不回显请求头/密钥
            body_preview = resp.text[:200].replace("\n", " ")
            raise LLMError(f"LLM HTTP {resp.status_code}: {body_preview}")

        try:
            data = resp.json()
            choice = data["choices"][0]
            msg = choice["message"]
        except (ValueError, KeyError, IndexError, TypeError) as e:
            raise LLMError(f"LLM 响应结构异常：{type(e).__name__}") from e

        raw_tcs = msg.get("tool_calls") or []
        parsed_tcs: list[dict] = []
        for tc in raw_tcs:
            fn = tc.get("function") or {}
            raw_args = fn.get("arguments", "{}")
            if isinstance(raw_args, str):
                try:
                    args = json.loads(raw_args) if raw_args.strip() else {}
                except ValueError:
                    args = {}
            elif isinstance(raw_args, dict):
                args = raw_args
            else:
                args = {}
            parsed_tcs.append({
                "id": tc.get("id") or f"call_{len(parsed_tcs) + 1}",
                "name": fn.get("name", ""),
                "arguments": args,
                "raw_arguments": raw_args if isinstance(raw_args, str) else json.dumps(args, ensure_ascii=False),
            })

        usage = data.get("usage") or {}
        served = str(data.get("model") or self.model)
        return LLMResult(
            content=(msg.get("content") or "").strip(),
            tool_calls=parsed_tcs,
            model=served,
            requested_model=self.model,
            served_model=served,
            prompt_tokens=int(usage.get("prompt_tokens") or 0),
            completion_tokens=int(usage.get("completion_tokens") or 0),
            total_tokens=int(usage.get("total_tokens") or 0),
            latency_ms=latency_ms,
            redaction_counts=delta_counts,
            prompt_version=self.prompt_version,
        )


def get_llm_client() -> OpenAICompatClient | None:
    """按环境变量 / .env 返回受控 LLM 客户端；未配置或 LLM_MODE=off 时返回 None。"""
    s = config.llm_settings()
    if not s["configured"]:
        return None
    return OpenAICompatClient(
        base_url=s["base_url"],
        api_key=s["api_key"],
        model=s["model"],
        timeout_sec=s["timeout_sec"],
        prompt_version=s["prompt_version"],
    )
