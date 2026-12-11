"""IPv4 HTTP, origin-protected mutations, allowlisted assets and byte-range media."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
from pathlib import Path
import re
import select
import socket
import time
from urllib.parse import parse_qs, unquote, urlsplit

from .common import APIError


class Server(ThreadingHTTPServer):
    daemon_threads = True
    stopping = False


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    server_version = 'CameraClient/1.0'

    def setup(self):
        super().setup()
        self.connection.settimeout(15)

    def end_headers(self):
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'same-origin')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; media-src 'self' blob:; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'")
        super().end_headers()

    def _check_request(self, mutation=False):
        port = self.server.server_port
        # The accepted socket identifies the local interface without trusting DNS or proxy headers.
        addresses = {self.connection.getsockname()[0], 'localhost', '127.0.0.1'}
        hosts = {f'{address}:{port}' for address in addresses}
        if port == 80:
            hosts.update(addresses)
        host = self.headers.get('Host', '').lower()
        if host not in hosts:
            raise APIError('请使用服务器的 IP 地址访问', 403)
        authority = host.removesuffix(':80') if port == 80 else host
        origin = self.headers.get('Origin')
        if origin and origin != f'http://{authority}':
            raise APIError('拒绝来自其他网站的请求', 403)
        if self.headers.get('Sec-Fetch-Site') == 'cross-site':
            raise APIError('拒绝跨站请求', 403)
        if self.server.stopping:
            raise APIError('服务正在停止', 503)
        if mutation and (self.headers.get('X-Camera-Request') != '1' or self.headers.get_content_type() != 'application/json'):
            raise APIError('控制接口需要同源 JSON 请求', 403)

    def _json(self, data, status=200):
        body = json.dumps(data, ensure_ascii=False, allow_nan=False).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    def _dispatch(self, mutation=False):
        try:
            self._check_request(mutation)
            parsed = urlsplit(self.path)
            path, query = unquote(parsed.path), parse_qs(parsed.query)
            if mutation:
                try:
                    size = int(self.headers.get('Content-Length', '0'))
                    if not 0 < size <= 16384:
                        raise ValueError()
                    value = json.loads(self.rfile.read(size), parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
                    if not isinstance(value, dict):
                        raise ValueError()
                except (ValueError, UnicodeDecodeError):
                    self.close_connection = True
                    raise APIError('无效 JSON 请求，最大 16 KB')
                if path == '/api/live/record' and self.command == 'POST':
                    with self.server.service.live.stream(value) as proc:
                        return self._stream_mp4(proc, 15, '无法录制，请检查摄像机主码流和网络连接')
                if path == '/api/sd/direct' and self.command == 'POST':
                    with self.server.service.sd.direct(value) as proc:
                        return self._stream_mp4(proc, 90, '无法开始直接播放，请检查相机连接或重新查询录像')
                return self._json(self.server.service.mutate(self.command, path, value))
            if path == '/__camera_health':
                return self._json({'service': 'tplink-camera', 'backend': True, 'root': str(self.server.root),
                                   'pid': os.getpid(), 'instance': self.server.instance})
            if path == '/api/preview.mjpeg':
                return self._preview(query)
            sd = re.fullmatch(r'/api/sd/([a-f0-9]{32})/(video|full)', path)
            if sd:
                media, name = self.server.service.sd.media(sd[1], sd[2] == 'full')
                return self._file(media, 'video/mp4', name)
            match = re.fullmatch(r'/api/exports/([a-f0-9]{32})/download', path)
            if match:
                task = next((t for t in self.server.service.store.jobs() if t['id'] == match[1]), None)
                if not task or task['status'] != 'completed':
                    raise APIError('导出文件尚未就绪或不存在', 404)
                return self._file(self.server.service.store.exports / f'{task["id"]}.mp4', 'video/mp4', task['filename'])
            if path.startswith('/api/'):
                return self._json(self.server.service.get(path, query))
            if path == '/':
                path = '/index.html'
            if path not in ('/index.html', '/multiview.html', '/client.css', '/src/service.js',
                            '/src/tplink-client.js', '/src/multiview.js', '/src/live-controls.js', '/src/direct-playback.js'):
                raise APIError('页面不存在', 404)
            target = (self.server.root / path.lstrip('/')).resolve()
            if not target.is_relative_to(self.server.root):
                raise APIError('页面不存在', 404)
            return self._file(target, mimetypes.guess_type(str(target))[0] or 'application/octet-stream')
        except APIError as error:
            if mutation:
                self.close_connection = True
            self._json({'error': str(error)}, error.status)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True
        except Exception as error:
            self.log_error('Request failed: %s', error)
            self._json({'error': '后台操作失败，请检查服务日志后重试'}, 500)

    def _file(self, path, content_type, filename=None):
        try:
            file = path.open('rb')
        except (FileNotFoundError, IsADirectoryError):
            raise APIError('文件不存在或回放缓存已过期', 404)
        with file:
            size = os.fstat(file.fileno()).st_size
            start, end = 0, size - 1
            header = self.headers.get('Range')
            if header:
                match = re.fullmatch(r'bytes=(\d*)-(\d*)', header)
                if not match or not any(match.groups()):
                    start = size
                elif match[1]:
                    start = int(match[1])
                    end = min(end, int(match[2])) if match[2] else end
                else:
                    start = max(0, size - int(match[2]))
                if start >= size or end < start:
                    self.send_response(416)
                    self.send_header('Content-Range', f'bytes */{size}')
                    self.send_header('Content-Length', '0')
                    self.end_headers()
                    return
            self.send_response(206 if header else 200)
            self.send_header('Content-Type', content_type)
            self.send_header('Accept-Ranges', 'bytes')
            self.send_header('Content-Length', str(max(0, end - start + 1)))
            if header:
                self.send_header('Content-Range', f'bytes {start}-{end}/{size}')
            if filename:
                self.send_header('Content-Disposition', f'attachment; filename="{filename}"')
            self.end_headers()
            if self.command == 'HEAD':
                return
            file.seek(start)
            remaining = end - start + 1
            while remaining > 0:
                chunk = file.read(min(65536, remaining))
                if not chunk:
                    break
                self.wfile.write(chunk)
                remaining -= len(chunk)

    def _stream_mp4(self, proc, timeout, error_message):
        started = False
        deadline = time.monotonic() + timeout
        while not self.server.stopping:
            ready, _, _ = select.select([proc.stdout, self.connection], [], [], 1)
            if self.connection in ready and not self.connection.recv(1, socket.MSG_PEEK):
                self.close_connection = True
                return
            if proc.stdout in ready:
                chunk = os.read(proc.stdout.fileno(), 65536)
                if not chunk:
                    if started and proc.wait(timeout=5) == 0:
                        self.wfile.write(b'0\r\n\r\n')
                    break
                if not started:
                    self.send_response(200)
                    self.send_header('Content-Type', 'video/mp4')
                    self.send_header('Transfer-Encoding', 'chunked')
                    self.send_header('Connection', 'close')
                    self.end_headers()
                    self.close_connection = started = True
                self.wfile.write(f'{len(chunk):x}\r\n'.encode() + chunk + b'\r\n')
                deadline = time.monotonic() + timeout
            elif time.monotonic() >= deadline:
                break
        if not started:
            raise APIError(error_message, 502)

    def _preview(self, query):
        channel = query.get('channel', [''])[0]
        service = self.server.service
        capture = service.rtsp.get(channel)
        if capture is None:
            raise APIError('通道不存在', 404)
        viewer = query.get('viewer', [''])[0]
        if not re.fullmatch(r'[a-zA-Z0-9-]{16,64}', viewer):
            raise APIError('无效预览会话')
        if not capture.process or capture.process.poll() is not None or not capture.frame:
            raise APIError('请先开启实时预览', 409)
        self.send_response(200)
        self.send_header('Content-Type', 'multipart/x-mixed-replace; boundary=camera-frame')
        self.send_header('Connection', 'close')
        self.end_headers()
        self.close_connection = True
        if self.command == 'HEAD':
            return
        capture.viewer_open(viewer)
        number = -1
        try:
            while not self.server.stopping:
                with capture.condition:
                    capture.condition.wait_for(lambda: capture.frame_number != number or not capture.frame, timeout=3)
                    if viewer not in capture.viewers or not capture.frame:
                        break
                    number, frame = capture.frame_number, capture.frame
                self.wfile.write(b'--camera-frame\r\nContent-Type: image/jpeg\r\nContent-Length: ' +
                                 str(len(frame)).encode() + b'\r\n\r\n' + frame + b'\r\n')
                self.wfile.flush()
        finally:
            capture.viewer_close(viewer)

    def do_GET(self):
        self._dispatch()

    def do_HEAD(self):
        self._dispatch()

    def do_POST(self):
        self._dispatch(True)

    def do_PUT(self):
        self._dispatch(True)

    def log_message(self, message, *args):
        if urlsplit(self.path).path not in ('/__camera_health', '/api/rtsp', '/api/exports'):
            super().log_message(message, *args)
