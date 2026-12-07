"""Share one in-memory MJPEG preview per RTSP camera."""
import subprocess
import threading
import time
from urllib.parse import urlsplit

from .common import APIError, executable, media_process


class RtspPreview:
    def __init__(self, store, channel):
        self.store = store
        self.channel = channel
        self.config = store.get_setting(channel)
        self.lock = threading.RLock()
        self.condition = threading.Condition()
        self.process = self.reader = self.frame = None
        self.frame_number = 0
        self.viewers = set()
        self.preview_until = self.last_frame = 0
        self.error = ''

    def configure(self, value):
        name, url = value.get('name'), value.get('url')
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 60:
            raise APIError('请输入 1 到 60 个字符的通道名称')
        if 'url' not in value:
            url = self.config.get('url')
            if not url:
                raise APIError('请先填写设备连接信息')
            if 'streamPath' in value:
                path = value['streamPath']
                if not isinstance(path, str) or not path.startswith('/') or '#' in path:
                    raise APIError('请输入有效的 RTSP 路径')
                url = 'rtsp://' + urlsplit(url).netloc + path
        if not isinstance(url, str) or len(url) > 2048 or any(ord(c) < 33 or c.isspace() for c in url):
            raise APIError('请输入有效的 RTSP 地址')
        try:
            parsed = urlsplit(url)
            if parsed.scheme != 'rtsp' or not parsed.hostname or parsed.port == 0 or parsed.fragment:
                raise ValueError()
        except ValueError:
            raise APIError('请输入 rtsp:// 开头的摄像头地址，含主机名和有效端口') from None
        with self.lock:
            if url != self.config.get('url'):
                self.stop()
            self.config = self.store.save_setting(self.channel, {'name': name.strip(), 'url': url})
            self.error = ''
            return self.status()

    def status(self):
        proc = self.process
        active = proc is not None and proc.poll() is None and bool(self.frame)
        address = urlsplit(self.config.get('url', ''))
        quality = 'custom' if address.query or address.path not in ('/stream1', '/stream2') else address.path[1:]
        return {'quality': quality, 'id': self.channel, 'name': self.config.get('name', '通道 ' + self.channel[-1]),
                'configured': bool(self.config), 'stream': proc.pid if active else None,
                'error': self.error}

    def start(self):
        with self.lock:
            if not self.config:
                raise APIError('请先设置设备', 409)
            self.preview_until = time.monotonic() + 10
            if self.process and self.process.poll() is None and self.frame:
                return
            self.stop()
            ffmpeg = executable('ffmpeg')
            if not ffmpeg:
                raise APIError('实时预览需要 FFmpeg，请运行 ./setup.sh', 503)
            self.error = ''
            args = [ffmpeg, '-nostdin', '-loglevel', 'quiet', '-rtsp_transport', 'tcp',
                    '-allowed_media_types', 'video', '-i', self.config['url'], '-an',
                    '-vf', 'fps=5,scale=640:-2', '-c:v', 'mjpeg', '-threads', '1',
                    '-q:v', '6', '-f', 'image2pipe', 'pipe:1']
            self.process = media_process(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                         stderr=subprocess.DEVNULL, bufsize=0, start_new_session=True)
            self.reader = threading.Thread(target=self._read_frames, args=(self.process,), daemon=True)
            self.reader.start()
            with self.condition:
                self.condition.wait_for(lambda: self.frame is not None or self.process.poll() is not None, timeout=8)
            if self.frame is None:
                self.stop()
                self.error = '未收到画面，请检查设备地址、账号和 RTSP 路径'
                raise APIError(self.error, 409)
            self.preview_until = time.monotonic() + 10

    def _read_frames(self, process):
        buffer = bytearray()
        with process.stdout as stream:
            while chunk := stream.read(65536):
                buffer.extend(chunk)
                while True:
                    start = buffer.find(b'\xff\xd8')
                    end = buffer.find(b'\xff\xd9', max(0, start + 2))
                    if start < 0 or end < 0:
                        break
                    frame = bytes(buffer[start:end + 2])
                    del buffer[:end + 2]
                    with self.condition:
                        self.frame = frame
                        self.frame_number += 1
                        self.last_frame = time.monotonic()
                        self.condition.notify_all()
                if len(buffer) > 4 * 1024 * 1024:
                    buffer.clear()
        with self.condition:
            self.condition.notify_all()

    def stop(self):
        with self.lock:
            if self.process and self.process.poll() is None:
                self.process.terminate()
                try:
                    self.process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait()
            if self.reader:
                self.reader.join()
            self.process = self.reader = None
            with self.condition:
                self.frame = None
                self.viewers.clear()
                self.condition.notify_all()

    def viewer_open(self, viewer):
        with self.condition:
            self.viewers.add(viewer)

    def viewer_close(self, viewer):
        with self.condition:
            self.viewers.discard(viewer)
            self.preview_until = time.monotonic() + 2
            self.condition.notify_all()

    def housekeeping(self):
        with self.lock:
            if not self.process:
                return
            now = time.monotonic()
            if self.process.poll() is not None or now - self.last_frame > 15:
                self.stop()
                self.error = '实时连接已断开，可重新开启预览'
            elif not self.viewers and now > self.preview_until:
                self.stop()
