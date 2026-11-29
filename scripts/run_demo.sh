#!/usr/bin/env bash
# 一键启动：建虚拟环境 → 装依赖 → 跑测试 → 启动服务（http://127.0.0.1:8000）
set -euo pipefail
cd "$(dirname "$0")/.."
PY=${PYTHON:-python3}
if [ ! -d .venv ]; then "$PY" -m venv .venv; fi
. .venv/bin/activate
pip install -q -r requirements.txt
RAG_EMBED="${RAG_EMBED:-tfidf}" python -m pytest -q
echo "UI:  http://127.0.0.1:8000/"
echo "API: http://127.0.0.1:8000/docs"
exec uvicorn src.api.main:app --host 127.0.0.1 --port "${PORT:-8000}"
