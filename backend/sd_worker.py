"""Isolated media worker. Its process group owns all download and codec subprocesses."""
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from .common import executable


def publish(directory, **info):
    tmp = directory / 'state.tmp'
    tmp.write_text(json.dumps(info))
    tmp.replace(directory / 'state.json')


def prepare(directory, spec):
    from scripts import tplink_sd as sd

    item = spec['item']
    if shutil.disk_usage(directory).free < max(256_000_000, item['size'] * 7):
        raise ValueError('本机可用空间不足，请释放磁盘空间后重试')
    with sd.recording_session(spec['account'], item) as session:
        with tempfile.TemporaryDirectory(dir=directory) as tmp:
            def progress(size):
                publish(directory, stage='正在读取 SD 卡', percent=min(99, round(100 * size / max(1, item['size']))))
            progress(0)
            payloads = sd.receive(Path(tmp), *session, item, progress)
            publish(directory, stage='正在封装录像')
            sd.remux(Path(tmp), payloads, directory / 'full.mp4')
    if spec['kind'] == 'source':
        publish(directory, stage='就绪', duration=media_duration(directory / 'full.mp4'))
        return
    publish(directory, stage='正在生成浏览器预览')
    subprocess.run([executable('ffmpeg'), '-nostdin', '-v', 'error', '-xerror', '-i', directory / 'full.mp4',
                    '-vf', "scale=w='min(iw,1280)':h=-2", '-c:v', 'libx264', '-threads', '2',
                    '-preset', 'veryfast', '-crf', '22', '-pix_fmt', 'yuv420p', '-c:a', 'copy',
                    '-movflags', '+faststart', directory / 'preview.mp4'], check=True)
    publish(directory, stage='就绪', duration=media_duration(directory / 'preview.mp4'))


def media_duration(path):
    duration = float(subprocess.check_output([executable('ffprobe'), '-v', 'error', '-show_entries',
                     'format=duration', '-of', 'csv=p=0', path]))
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError('所选区间没有可播放的画面')
    return duration


def clip(directory, spec):
    start, end = spec['start'], spec['end']
    source = directory.parent / spec['source'] / 'full.mp4'
    segment = spec['kind'] == 'segment'
    publish(directory, stage='正在准备两分钟片段' if segment else '正在剪辑')
    scale = ['-vf', "scale=w='min(iw,1280)':h=-2"] if segment else []
    subprocess.run([executable('ffmpeg'), '-nostdin', '-v', 'error', '-xerror', '-ss', str(start), '-i', source,
                    '-t', str(end - start), '-map', '0:v:0', '-map', '0:a:0', *scale, '-c:v', 'libx264',
                    '-threads', '2', '-preset', 'veryfast', '-crf', '19', '-pix_fmt', 'yuv420p',
                    '-c:a', 'aac', '-movflags', '+faststart', directory / 'clip.mp4'], check=True)
    publish(directory, stage='就绪', duration=media_duration(directory / 'clip.mp4'))


if __name__ == '__main__':
    work = Path(sys.argv[1])
    if executable('ffmpeg'):
        os.environ['PATH'] += os.pathsep + str(Path(executable('ffmpeg')).parent)
    try:
        spec = json.load(sys.stdin)
        (clip if spec['kind'] in ('clip', 'segment') else prepare)(work, spec)
    except Exception as error:
        # Some library exceptions include the session URL or command parameters.
        message = '录像处理失败，请检查设备连接、可用空间及媒体依赖后重试'
        if type(error) is ValueError and str(error).startswith(('设备', '媒体', '下载结束', 'SD 卡', '本机', '所选', '此工具', '登录失败')):
            message = str(error)
        if isinstance(error, OSError) and error.errno:
            message = f'录像读写失败（系统错误 {error.errno}）'
        if isinstance(error, (EOFError, ConnectionError, TimeoutError)):
            message = '设备媒体连接提前关闭或超时，请重新打开录像'
        if isinstance(error, subprocess.CalledProcessError):
            message = f'录像处理失败（{Path(error.cmd[0]).name}，退出码 {error.returncode}）'
        if isinstance(error, (ImportError, FileNotFoundError)):
            message = '缺少 SD 回放依赖，请运行 ./setup.sh 检查'
        # Keep exception text out of status responses, as HTTP errors can contain login tokens.
        if message.startswith('录像处理失败，请'):
            trace = error.__traceback__
            while trace.tb_next:
                trace = trace.tb_next
            message += f'（{type(error).__name__} · {trace.tb_frame.f_code.co_name}）'
        publish(work, error=message)
        sys.exit(1)
