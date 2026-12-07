#!/usr/bin/env bash
set -euo pipefail
project_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$project_dir"
if ! command -v python3 >/dev/null; then
  echo '需要 Python 3.10+。Ubuntu / Debian：sudo apt install python3' >&2
  exit 1
fi
python3 -c 'import sys; assert sys.version_info >= (3, 10), "需要 Python 3.10+"'
if [[ "$(uname -s)" != 'Linux' ]]; then
  echo '请在 Linux 上运行摄像机客户端。' >&2
  exit 1
fi
if ! command -v ffmpeg >/dev/null || ! command -v ffprobe >/dev/null; then
  if [[ ! -x .runtime/tools/ffmpeg/usr/bin/ffmpeg ]]; then
    if ! command -v apt-get >/dev/null || ! command -v dpkg-deb >/dev/null; then
      echo '请通过系统包管理器安装 ffmpeg（包括 ffprobe）。' >&2
      exit 1
    fi
    mkdir -p .runtime/tools/ffmpeg
    package_dir="$(mktemp -d "$project_dir/.runtime/tools/download-XXXXXX")"
    trap 'rm -rf -- "$package_dir"' EXIT
    echo '从已配置的系统软件源下载 FFmpeg，解压到项目 .runtime/tools，不修改系统安装。'
    (cd "$package_dir" && apt-get download ffmpeg)
    for package_file in "$package_dir"/ffmpeg_*.deb; do
      dpkg-deb -x "$package_file" "$project_dir/.runtime/tools/ffmpeg"
    done
  fi
fi
python3 - <<'PY'
import subprocess
from backend.common import executable
for name in ('ffmpeg', 'ffprobe'):
    path = executable(name)
    result = subprocess.run([path, '-version'], capture_output=True, text=True) if path else None
    if result is None or result.returncode:
        raise SystemExit('FFmpeg 的系统共享库不完整。Ubuntu / Debian 请执行：sudo apt install ffmpeg')
    print(name + '：' + path)
result = subprocess.run([executable('ffmpeg'), '-hide_banner', '-encoders'], capture_output=True, text=True)
if 'libx264' not in result.stdout:
    raise SystemExit('FFmpeg 需要包含 libx264 编码器，请安装完整的系统 FFmpeg 软件包。')
try:
    import requests, cryptography
except ImportError:
    raise SystemExit('SD 回放需要 python3-requests 和 python3-cryptography')
from shutil import which
plugins = ('rtpstreamdepay', 'rtpjitterbuffer', 'rtph265depay', 'rtppcmadepay',
           'capssetter', 'matroskamux', 'alawdec')
if not which('gst-launch-1.0') or not which('gst-inspect-1.0') or any(
        subprocess.run(['gst-inspect-1.0', '--exists', plugin]).returncode for plugin in plugins):
    raise SystemExit('SD 回放需要 gstreamer1.0-tools、gstreamer1.0-plugins-base 和 gstreamer1.0-plugins-good')
print('依赖已就绪。运行 ./start.sh，然后打开 http://localhost:4173')
PY
