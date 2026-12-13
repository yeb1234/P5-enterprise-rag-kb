#!/usr/bin/env bash
# 全量测试入口（macOS / Linux）
#
#   bash scripts/run_all_tests.sh
#   bash scripts/run_all_tests.sh webapp      # 只跑名字含 webapp 的用例
#
# 依赖：本机 PostgreSQL（业务库 kb）与 .venv。测试每个进程用独立 schema，跑完自动 DROP。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

if [[ -z "${WEBAPP_DATABASE_URL:-}" && -f .env ]]; then
  WEBAPP_DATABASE_URL="$(grep -E '^\s*WEBAPP_DATABASE_URL\s*=' .env | head -n1 | cut -d= -f2- | xargs)"
  export WEBAPP_DATABASE_URL
fi
if [[ -z "${WEBAPP_DATABASE_URL:-}" ]]; then
  echo "WEBAPP_DATABASE_URL 未设置：请在 .env 或用环境变量指定 kb_app 的 DSN" >&2
  exit 1
fi

export PYTHONPATH="$ROOT/backend:$ROOT/agent/graphs:$ROOT/agent/retriever:$ROOT/agent/harness:$ROOT/evals:$ROOT/delivery"
export LANGFUSE_TRACING=0
export PARSING_OFFLINE=1

PY="${PYTHON:-.venv/bin/python}"
if [[ ! -x "$PY" ]]; then
  PY="python3"
fi

if [[ $# -gt 0 ]]; then
  exec "$PY" -m pytest -k "$1"
fi
exec "$PY" -m pytest
