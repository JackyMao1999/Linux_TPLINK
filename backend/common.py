from concurrent.futures import ThreadPoolExecutor
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parent.parent
# Linux parent-death signals are tied to the spawning *thread*. HTTP handler
# threads are short-lived, so media children must be created by a durable owner.
MEDIA_OWNER = ThreadPoolExecutor(max_workers=1, thread_name_prefix='media-owner')


class APIError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def camera_source(store, channel):
    if not isinstance(channel, str) or not re.fullmatch('rtsp-[1-4]', channel):
        raise APIError('请选择设备通道')
    url = store.get_setting(channel).get('url', '')
    addr = urlsplit(url)
    if not addr.hostname or not addr.username or not addr.password:
        raise APIError('请先在设备设置中填写带有设备账号的 RTSP 地址', 409)
    return url, [addr.hostname, unquote(addr.username), unquote(addr.password)]


def executable(name):
    local = ROOT / '.runtime/tools/ffmpeg/usr/bin' / name
    return shutil.which(name) or (str(local) if local.is_file() else None)


def media_process(args, **kwargs):
    return MEDIA_OWNER.submit(subprocess.Popen,
        [sys.executable, str(ROOT / 'scripts/media_runner.py'), str(os.getpid()), *args], **kwargs).result()


def seconds(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise APIError('起止时间必须为有效秒数')
    return value
