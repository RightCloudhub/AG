#!/usr/bin/env bash
# Launch the complete Web app using the repository's virtual environment.
set -euo pipefail

RUN_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$RUN_ROOT"

usage() {
  cat <<'MSG'
用法: ./scripts/run_webapp.sh [--check]

默认启动完整 Web 应用、真实模型、上传自动处理和本地持久化。
读取仓库 .env，已导出的环境变量优先；缺少依赖时调用 scripts/setup.sh。

  --check    只检查本地配置和监听端口，不启动应用、不调用模型
  -h, --help 显示帮助

常用环境变量（也可写入 .env）：
  AGR_API_HOST       监听地址，默认 127.0.0.1
  AGR_API_PORT       端口，默认 8000
  AGR_WEB_ORIGIN     浏览器来源，默认按监听地址和端口生成
  AGR_PROFILE        存储配置，默认 offline（本地图谱和索引）
  AGR_PERSIST_LOCAL_STORES  默认 1；图谱落盘，重启恢复本地索引
  AGR_RUNTIME_DIR    业务数据目录，默认 data/processed
  AGR_ALLOW_LLM      默认 1；设为 0 使用离线模型
  AGR_INGEST_INLINE  默认 1；设为 0 停用上传处理器

示例：
  ./scripts/run_webapp.sh
  AGR_API_PORT=8001 ./scripts/run_webapp.sh
  AGR_ALLOW_LLM=0 ./scripts/run_webapp.sh

前台运行，按 Ctrl+C 停止。模型凭据使用现有 LLM_* 配置。
MSG
}

case "${1:-}" in
  -h|--help) usage; exit 0 ;;
  ""|--check) ;;
  *) usage >&2; exit 2 ;;
esac
if (( $# > 1 )); then usage >&2; exit 2; fi

RUN_PYTHON="$RUN_ROOT/.venv/bin/python"
if ! "$RUN_PYTHON" -c 'import dotenv, uvicorn, agentic_graphrag.webapp.app' 2>/dev/null; then
  "$RUN_ROOT/scripts/setup.sh" --locked --extras dev,webapp --inexact
fi

exec "$RUN_PYTHON" "$RUN_ROOT/scripts/run_webapp.py" "$@"
