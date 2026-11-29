"""全局配置：路径、阈值。所有金额单位统一为「万元」，用 Decimal 计算。"""
from __future__ import annotations

import os
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv(path: Path) -> None:
    """轻量读取根目录 .env（纯标准库；shell 已显式设置的环境变量优先，不覆盖）。"""
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        k = k.strip()
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
            v = v[1:-1]
        if k:
            os.environ.setdefault(k, v)


_load_dotenv(ROOT / ".env")
DATA_DIR = ROOT / "data"
SAMPLES_DIR = DATA_DIR / "samples"
REAL_DIR = DATA_DIR / "real"          # 真实公开年报（巨潮资讯网）节选，见 data/real/SOURCES.md
EVAL_DIR = DATA_DIR / "eval"
CONFIG_DIR = ROOT / "config"
CHECKLIST_PATH = CONFIG_DIR / "checklist.json"
RULES_CONFIG_PATH = CONFIG_DIR / "rules.json"
ARTIFACTS_DIR = ROOT / "artifacts"

# 运行期数据（SQLite + 上传文件），可用环境变量覆盖，便于 Docker / 测试隔离
RUNTIME_DIR = Path(os.environ.get("PRECHECK_RUNTIME_DIR", ROOT / "runtime"))
DB_PATH = Path(os.environ.get("PRECHECK_DB", RUNTIME_DIR / "precheck.db"))
UPLOAD_DIR = Path(os.environ.get("PRECHECK_UPLOAD_DIR", RUNTIME_DIR / "uploads"))

# 认证：JWT（HS256）。演示默认密钥仅用于本地，生产必须通过环境变量覆盖
JWT_SECRET = os.environ.get("PRECHECK_JWT_SECRET", "dev-local-only-jwt-secret-change-me-32b")
JWT_ALGORITHM = "HS256"
JWT_EXPIRE_MINUTES = int(os.environ.get("PRECHECK_JWT_EXPIRE_MINUTES", "120"))
DEMO_AUTH_ENABLED = os.environ.get("DEMO_AUTH_ENABLED", "1").lower() in ("1", "true", "yes")

# 勾稽容差：报表四舍五入到 0.01 万元，允许 ±0.01 的尾差
AMOUNT_TOLERANCE = Decimal("0.01")

# RAG 门控
RAG_TOP_K = 4
RAG_RRF_K = 60
RAG_MIN_TERM_COVERAGE = 0.5   # top 证据块需覆盖问题关键词的比例
RAG_MIN_BM25 = 1.0            # top BM25 原始分下限
# 向量后端：bge（BAAI/bge-small-zh-v1.5，不可用时自动退回 tfidf）| tfidf
RAG_MIN_DENSE = 0.60           # BGE 余弦相似度放行线（仅 bge 后端；在 dev 集上定）
RAG_MIN_DENSE_COVERAGE = 0.34  # 走向量放行时仍要求的最低关键词覆盖
RAG_EMBED = os.getenv("RAG_EMBED", "bge")
RAG_EMBED_MODEL = os.getenv("RAG_EMBED_MODEL", "BAAI/bge-small-zh-v1.5")
os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")   # 国内镜像；已设置则尊重外部配置

# 受控大模型接入（标准 OpenAI 兼容协议；默认 off 保持 CI 与离线模式零外发）
LLM_PROMPT_VERSION = "v2.0-controlled"


def llm_settings() -> dict:
    """动态读取 LLM 运行配置，便于单测 monkeypatch 环境变量及本地 .env 切换。"""
    mode = os.environ.get("LLM_MODE", "off").strip().lower()
    base_url = os.environ.get("LLM_BASE_URL", "https://api.deepseek.com/v1").strip().rstrip("/")
    api_key = os.environ.get("LLM_API_KEY", "").strip()
    model = os.environ.get("LLM_MODEL", "deepseek-chat").strip()
    try:
        timeout_sec = float(os.environ.get("LLM_TIMEOUT_SEC", "25"))
    except ValueError:
        timeout_sec = 25.0
    return {
        "mode": mode,
        "base_url": base_url,
        "api_key": api_key,
        "model": model,
        "timeout_sec": timeout_sec,
        "prompt_version": LLM_PROMPT_VERSION,
        "configured": bool(mode == "openai_compat" and api_key),
    }
