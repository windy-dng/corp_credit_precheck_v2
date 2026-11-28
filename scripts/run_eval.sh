#!/usr/bin/env bash
# 跑全量评测，输出 artifacts/eval_report.{json,md}
set -euo pipefail
cd "$(dirname "$0")/.."
. .venv/bin/activate
python -m src.eval_runner
