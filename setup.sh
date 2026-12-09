#!/usr/bin/env bash
set -euo pipefail
project_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
case "$#:${1:-}" in
  0:) ;;
  1:--install)
    if ! command -v apt-get >/dev/null; then
      echo '自动安装需要 apt-get。请按 README 安装依赖后运行 ./setup.sh。' >&2
      exit 1
    fi
    elevate=()
    if (( EUID != 0 )); then
      if ! command -v sudo >/dev/null; then
        echo '安装系统软件包需要 sudo 或 root 权限。' >&2
        exit 1
      fi
      elevate=(sudo)
    fi
    "${elevate[@]}" apt-get update
    "${elevate[@]}" apt-get install -y python3 python3-requests python3-cryptography tzdata ffmpeg \
      gstreamer1.0-tools gstreamer1.0-plugins-base gstreamer1.0-plugins-good
    ;;
  1:--help|1:-h) echo '用法：setup.sh [--install]（默认检查依赖，--install 使用 apt 安装后检查）'; exit 0 ;;
  *) echo '用法：setup.sh [--install]' >&2; exit 2 ;;
esac
exec "$project_dir/camera.sh" check
