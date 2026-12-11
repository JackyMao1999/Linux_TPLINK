"""Network camera previews and SD card playback."""
import fcntl
import re
import threading

from .common import APIError
from .live import LiveRecordings
from .ptz import control_ptz
from .rtsp import RtspPreview
from .sd import SDPlayback
from .storage import Store


class Service:
    def __init__(self, directory):
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.file_lock = (directory / 'service.lock').open('a')
        try:
            fcntl.flock(self.file_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self.file_lock.close()
            raise APIError('同一数据目录已有后台服务运行，请使用现有服务。', 409)
        self.store = Store(directory)
        self.rtsp = {f'rtsp-{n}': RtspPreview(self.store, f'rtsp-{n}') for n in range(1, 5)}
        self.live = LiveRecordings(self.store)
        self.ptz_lock = threading.Lock()
        self.sd = SDPlayback(self.store)
        self.closed = threading.Event()
        self.worker = threading.Thread(target=self._maintain, daemon=True)
        self.worker.start()

    def _maintain(self):
        while not self.closed.wait(2):
            for preview in self.rtsp.values():
                preview.housekeeping()
            self.sd.maintain()

    def get(self, path, query):
        match = re.fullmatch(r'/api/sd/jobs/([a-f0-9]{32})', path)
        if match:
            return self.sd.status(match[1])
        if path == '/api/rtsp':
            return [preview.status() for preview in self.rtsp.values()]
        if path == '/api/exports':
            return self.store.jobs()
        raise APIError('接口不存在', 404)

    def mutate(self, method, path, value):
        actions = {'/api/live/stop': self.live.stop,
                   '/api/sd/direct/stop': self.sd.stop_direct, '/api/sd/timeline': self.sd.timeline, '/api/sd/segment': self.sd.segment,
                   '/api/sd/list': self.sd.listing, '/api/sd/prepare': self.sd.prepare, '/api/sd/clip': self.sd.clip}
        if method == 'POST' and path in actions:
            return actions[path](value)
        match = re.fullmatch(r'/api/rtsp/(rtsp-[1-4])/ptz/(status|move)', path)
        if method == 'POST' and match:
            if self.closed.is_set():
                raise APIError('服务正在停止', 503)
            # The two lenses share a motor. Never queue movements behind a slow request.
            if not self.ptz_lock.acquire(blocking=False):
                raise APIError('云台忙，请稍后重试', 409)
            try:
                return control_ptz(self.store, match[1], match[2], value)
            finally:
                self.ptz_lock.release()
        match = re.fullmatch(r'/api/rtsp/(rtsp-[1-4])(?:/preview/(start|stop))?', path)
        if match:
            preview = self.rtsp[match[1]]
            with preview.lock:
                if self.closed.is_set():
                    raise APIError('服务正在停止', 503)
                if method == 'PUT' and not match[2]:
                    return preview.configure(value)
                if method == 'POST' and match[2]:
                    if match[2] == 'start':
                        preview.start()
                    else:
                        preview.viewer_close(value.get('viewerId', ''))
                    return preview.status()
        raise APIError('接口不存在', 404)

    def close(self):
        self.closed.set()
        self.worker.join()
        for preview in self.rtsp.values():
            preview.stop()
        self.live.close()
        self.sd.close()
        self.store.close()
        self.file_lock.close()
