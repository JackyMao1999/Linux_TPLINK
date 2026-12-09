"""Check the interpreter and media tools used by the camera service."""
from pathlib import Path
import shutil
import subprocess
import sys
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from backend.common import executable


def output(command):
    try:
        result = subprocess.run(command, capture_output=True, text=True, errors='replace', timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return result.stdout if result.returncode == 0 else None


def main():
    errors = []
    print(f'Python {sys.version.split()[0]}：{sys.executable}')
    for module in ('sqlite3', 'requests', 'cryptography.hazmat.primitives.asymmetric.padding'):
        try:
            __import__(module)
        except ImportError as error:
            errors.append(f'当前 Python 无法导入 {module}：{error}')
    try:
        ZoneInfo('Asia/Shanghai')
    except ZoneInfoNotFoundError:
        errors.append('缺少 Asia/Shanghai 时区数据（tzdata）')
    for name in ('ffmpeg', 'ffprobe'):
        path = executable(name)
        if not path or output([path, '-version']) is None:
            errors.append(f'无法运行 {name}，请检查可执行文件及其共享库')
        elif name == 'ffmpeg' and 'libx264' not in (output([path, '-hide_banner', '-encoders']) or '').split():
            errors.append('FFmpeg 缺少 libx264 编码器')
        else:
            print(f'{name}：{path}')
    plugins = ('rtpstreamdepay', 'rtpjitterbuffer', 'rtph265depay', 'rtppcmadepay',
               'capssetter', 'matroskamux', 'alawdec')
    if not shutil.which('gst-launch-1.0') or not shutil.which('gst-inspect-1.0'):
        errors.append('缺少 GStreamer 命令行工具')
    else:
        missing = [name for name in plugins if output(['gst-inspect-1.0', '--exists', name]) is None]
        if missing:
            errors.append('缺少 GStreamer 插件：' + ', '.join(missing))
    if errors:
        print('\n'.join(errors), file=sys.stderr)
        sys.exit('Debian / Ubuntu 可运行 ./setup.sh --install。使用系统包时请选用系统 Python。')
    print('依赖已就绪。运行 ./start.sh 启动服务。')


if __name__ == '__main__':
    main()
