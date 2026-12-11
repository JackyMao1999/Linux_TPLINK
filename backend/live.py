"""Stream original RTSP video and AAC audio to the requesting browser."""
from contextlib import contextmanager
import re
import subprocess
import threading
from urllib.parse import urlsplit

from .common import APIError, executable, media_process


def recording_url(url):
    address = urlsplit(url)
    # TP-LINK dual-lens cameras encode the lens in the path, not the query.
    if re.fullmatch(r'/stream2(?:&channel=[0-9]+)?', address.path):
        return address._replace(path=address.path.replace('/stream2', '/stream1', 1)).geturl()
    return url


class LiveRecordings:
    def __init__(self, store):
        self.store = store
        self.lock = threading.Lock()
        self.active = {}
        self.closed = False

    @contextmanager
    def stream(self, value):
        channel, token = value.get('channel'), value.get('viewer')
        if not isinstance(channel, str) or not re.fullmatch('rtsp-[1-4]', channel):
            raise APIError('请选择设备通道')
        if not isinstance(token, str) or not re.fullmatch('[0-9a-f]{32}', token):
            raise APIError('无效的录制会话')
        ffmpeg = executable('ffmpeg')
        if not ffmpeg:
            raise APIError('实时录制需要 FFmpeg', 503)
        with self.lock:
            if self.closed:
                raise APIError('服务正在停止', 503)
            if channel in self.active:
                raise APIError('该通道正在录制，请先停止已有录制', 409)
            url = self.store.get_setting(channel).get('url')
            if not url:
                raise APIError('请先设置设备', 409)
            # Each fragment is playable without a final seek. Only the audio is re-encoded.
            args = [ffmpeg, '-loglevel', 'error', '-rtsp_transport', 'tcp',
                    '-analyzeduration', '500000', '-probesize', '1024k', '-i', recording_url(url),
                    '-map', '0:v:0', '-map', '0:a:0?', '-c:v', 'copy',
                    '-c:a', 'aac', '-ar', '48000', '-b:a', '64k',
                    '-movflags', '+empty_moov+frag_keyframe+default_base_moof',
                    '-frag_duration', '1000000', '-flush_packets', '1', '-f', 'mp4', 'pipe:1']
            proc = media_process(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL, start_new_session=True)
            self.active[channel] = (token, proc)
        try:
            yield proc
        finally:
            with self.lock:
                self.active.pop(channel, None)
                if proc.poll() is None:
                    proc.kill()
                proc.wait()
                proc.stdout.close()
                proc.stdin.close()

    def stop(self, value):
        channel = value.get('channel')
        with self.lock:
            active = self.active.get(channel) if isinstance(channel, str) else None
            if not active or value.get('viewer') != active[0]:
                raise APIError('录制会话已结束或不匹配', 409)
            proc = active[1]
            if not proc.stdin.closed:
                # Let FFmpeg flush the last video fragment and the AAC encoder.
                try:
                    with proc.stdin:
                        proc.stdin.write(b'q\n')
                except BrokenPipeError:
                    pass
        return {'stopped': True}

    def close(self):
        with self.lock:
            self.closed = True
            for _, proc in self.active.values():
                if proc.poll() is None:
                    proc.kill()
                proc.wait()
