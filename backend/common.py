from concurrent.futures import ThreadPoolExecutor
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parent.parent
# Linux parent-death signals are tied to the spawning *thread*. HTTP handler
# threads are short-lived, so media children must be created by a durable owner.
MEDIA_OWNER = ThreadPoolExecutor(max_workers=1, thread_name_prefix='media-owner')


class APIError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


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
