#!/usr/bin/env bash
set -euo pipefail
project_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
case "${1:-}" in
  start|stop|status) script=launch.py ;;
  foreground) script=serve.py; shift ;;
  check) script=check_dependencies.py; shift ;;
  -h|--help) echo '用法：camera.sh {start|stop|status|foreground|check} [参数]'; exit 0 ;;
  *) echo '用法：camera.sh {start|stop|status|foreground|check} [参数]' >&2; exit 2 ;;
esac
if [[ "$(uname -s)" != Linux ]]; then
  echo '请在 Linux 上运行摄像机客户端。' >&2
  exit 1
fi
python_bin="${CAMERA_PYTHON:-python3}"
if ! command -v -- "$python_bin" >/dev/null || ! "$python_bin" -c 'import sys; sys.exit(sys.version_info < (3, 10))'; then
  echo "需要 Python 3.10+，当前解释器：$python_bin。可通过 CAMERA_PYTHON 指定路径。" >&2
  exit 1
fi
exec "$python_bin" "$project_dir/scripts/$script" "$@"
