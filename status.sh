#!/usr/bin/env bash
set -euo pipefail
project_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
if ! command -v python3 >/dev/null 2>&1; then
  echo "需要 Python 3，请先安装 python3 后重试。" >&2
  exit 1
fi
exec python3 "$project_dir/scripts/launch.py" status "$@"
