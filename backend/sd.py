"""On-demand SD playback cache and frame-accurate exports for configured cameras."""
from contextlib import contextmanager
import datetime as dt
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
import uuid
from urllib.parse import unquote, urlsplit
from zoneinfo import ZoneInfo

from .common import APIError, ROOT, media_process, seconds

ZONE = ZoneInfo('Asia/Shanghai')
PAGE_SIZE = 24


class SDPlayback:
    def __init__(self, store):
        self.store = store
        self.cache = store.root / 'sd-cache'
        # This directory contains only transient downloads belonging to this service.
        if self.cache.exists():
            for path in self.cache.iterdir():
                if path.is_dir() and re.fullmatch('[a-f0-9]{32}', path.name):
                    shutil.rmtree(path)
        self.cache.mkdir(mode=0o700, exist_ok=True)
        self.lock = threading.RLock()
        self.jobs = {}
        self.direct_players = {}
        self.secret = secrets.token_bytes(32)
        self.closed = False

    def source(self, channel):
        if not isinstance(channel, str) or not re.fullmatch('rtsp-[1-4]', channel):
            raise APIError('请选择设备通道')
        url = self.store.get_setting(channel).get('url', '')
        addr = urlsplit(url)
        if not addr.hostname or not addr.username or not addr.password:
            raise APIError('请先在设备设置中填写带有设备账号的 RTSP 地址', 409)
        return url, [addr.hostname, unquote(addr.username), unquote(addr.password)]

    def signature(self, channel, url, item):
        data = json.dumps([channel, url, item], sort_keys=True).encode()
        return hmac.new(self.secret, data, hashlib.sha256).hexdigest()

    def timeline(self, value):
        return self.listing({**value, 'fromTime': '00:00'}, page_size=1024)

    def listing(self, value, page_size=PAGE_SIZE):
        try:
            from scripts import tplink_sd as sd
        except ImportError:
            raise APIError('缺少 Python 回放依赖，请运行 ./setup.sh 检查', 503) from None
        channel = value.get('channel')
        url, (host, user, password) = self.source(channel)
        try:
            day = dt.date.fromisoformat(value['date'])
            clock = dt.datetime.strptime(value.get('fromTime', '00:00'), '%H:%M').time()
            start = dt.datetime.combine(day, clock, ZONE)
            stop = dt.datetime.combine(day + dt.timedelta(days=1), dt.time(), ZONE)
        except (ValueError, KeyError, TypeError):
            raise APIError('请选择有效日期和起始时间') from None
        offset = value.get('offset', 0)
        events = {'all': range(1, 65), 'continuous': [1], 'event': range(2, 65)}.get(str(value.get('filter', 'all')))
        if type(offset) != int or not 0 <= offset <= 10_000_000 or events is None:
            raise APIError('无效的录像筛选条件')
        try:
            with sd.requests.Session() as http:
                http.trust_env = False
                endpoint = sd.login(http, host, user, password)
                uid = int(sd.action(http, endpoint, 'system', 'get_user_id', {})['user_id'])
                rows, total = sd.file_page(http, endpoint, uid, int(start.timestamp()),
                                           int(stop.timestamp()) - 1,
                                           offset, page_size, events)
        except Exception as error:
            if type(error) is ValueError and '设备错误码' in str(error):
                raise APIError(str(error), 409) from None
            raise APIError('无法读取 SD 卡索引，请检查设备账号、网络和 SD 卡状态', 502) from None
        return {'dayStart': int(dt.datetime.combine(day, dt.time(), ZONE).timestamp()),
                'items': [dict(item=r, token=self.signature(channel, url, r)) for r in rows],
                'total': total, 'offset': offset, 'next': offset + len(rows) if rows and offset + len(rows) < total else None}

    def _workers_full(self):
        return len(self.direct_players) + sum('process' in job for job in self.jobs.values()) >= 2

    def _launch(self, spec, **meta):
        if self.closed:
            raise APIError('服务正在关闭', 503)
        if self._workers_full():
            raise APIError('已有两个录像任务正在处理，请稍后重试', 409)
        ident = uuid.uuid4().hex
        work = self.cache / ident
        work.mkdir(mode=0o700)
        try:
            proc = media_process([sys.executable, '-m', 'backend.sd_worker', str(work)], cwd=ROOT,
                                    stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    start_new_session=True)
            try:
                proc.stdin.write(json.dumps(spec).encode())
            finally:
                proc.stdin.close()
        except Exception:
            if 'proc' in locals():
                proc.kill()
                proc.wait()
            shutil.rmtree(work)
            raise
        self.jobs[ident] = dict(meta, id=ident, kind=spec['kind'], status='processing',
                                touched=time.monotonic(), process=proc)
        return self.jobs[ident]

    def _recording(self, value):
        channel, item, token = value.get('channel'), value.get('item'), value.get('token')
        url, account = self.source(channel)
        if not isinstance(token, str) or not token.isascii() or not hmac.compare_digest(token, self.signature(channel, url, item)):
            raise APIError('设备或录像列表已变更，请重新查询', 409)
        return channel, item, token, account

    @contextmanager
    def direct(self, value):
        _, item, _, account = self._recording(value)
        viewer = value.get('viewer')
        if not isinstance(viewer, str) or not re.fullmatch('[a-f0-9]{32}', viewer):
            raise APIError('无效的回放会话')
        with self.lock:
            if self.closed or self._workers_full() or viewer in self.direct_players:
                raise APIError('录像任务正在使用，请稍后重试', 409)
            proc = media_process([sys.executable, '-m', 'backend.sd_direct'], cwd=ROOT,
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                 start_new_session=True)
            self.direct_players[viewer] = proc
        try:
            with proc.stdin:
                proc.stdin.write(json.dumps({'account': account, 'item': item}).encode())
            yield proc
        finally:
            with self.lock:
                if self.direct_players.get(viewer) is proc:
                    self.stop_direct({'viewer': viewer})
            proc.stdout.close()

    def stop_direct(self, value):
        viewer = value.get('viewer')
        if not isinstance(viewer, str):
            raise APIError('无效的回放会话')
        with self.lock:
            proc = self.direct_players.pop(viewer, None)
            if proc and proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                proc.wait()
        return {'stopped': True}

    def _source_job(self, channel, item, token, account, kind, allow_download):
        for job in self.jobs.values():
            if job.get('token') == token and job['status'] != 'failed' and (job['kind'] == kind or job['kind'] == 'prepare'):
                return self.status(job['id'])
        if not allow_download:
            return {'status': 'confirmation', 'bytes': item['size']}
        if kind == 'source' and self._workers_full():
            return {'status': 'waiting'}
        prefix = dt.datetime.fromtimestamp(item['start'], ZONE).strftime('%Y%m%d-%H%M%S')
        job = self._launch({'kind': kind, 'account': account, 'item': item},
                           channel=channel, token=token, stamp=item['start'], filename=f'{channel}_{prefix}.mp4')
        return self.status(job['id'])

    def prepare(self, value):
        recording = self._recording(value)
        with self.lock:
            self.maintain()
            return self._source_job(*recording, 'prepare', True)

    def segment(self, value):
        channel, item, token, account = self._recording(value)
        at = value.get('at')
        if type(at) != int or not item['start'] <= at < max(item['end'], item['start'] + 1):
            raise APIError('所选时刻超出录像范围')
        with self.lock:
            self.maintain()
            source = self._source_job(channel, item, token, account, 'source', value.get('cache') is True)
            if source['status'] != 'completed':
                return source
            offset = (at - item['start']) // 120 * 120
            end = min(offset + 120, source['duration'])
            if offset >= end:
                raise APIError('所选时刻没有可播放的画面', 409)
            for job in self.jobs.values():
                if (job['kind'] == 'segment' and job.get('source') == source['id']
                        and job['offset'] == offset and job['status'] != 'failed'):
                    return self.status(job['id'])
            if self._workers_full():
                return {'status': 'waiting'}
            stamp = item['start'] + offset
            start_label = dt.datetime.fromtimestamp(stamp, ZONE).strftime('%Y%m%d-%H%M%S')
            end_label = dt.datetime.fromtimestamp(item['start'] + end, ZONE).strftime('%Y%m%d-%H%M%S')
            job = self._launch({'kind': 'segment', 'source': source['id'], 'start': offset, 'end': end},
                               source=source['id'], offset=offset, filename=f'{channel}_{start_label}_{end_label}.mp4')
            return self.status(job['id'])

    def _state(self, ident):
        try:
            return json.loads((self.cache / ident / 'state.json').read_text())
        except FileNotFoundError:
            return {}

    def maintain(self):
        with self.lock:
            now = time.monotonic()
            for ident, job in list(self.jobs.items()):
                proc = job.get('process')
                if proc is not None:
                    if proc.poll() is None:
                        continue
                    state = self._state(ident)
                    job['touched'] = now
                    error = state.get('error', '录像处理已中断，请重试') if proc.returncode else ''
                    if not error:
                        try:
                            if job['kind'] == 'clip':
                                (self.cache / ident / 'clip.mp4').replace(self.store.exports / (ident + '.mp4'))
                            else:
                                job['duration'] = state['duration']
                        except (OSError, KeyError):
                            error = 'SD 卡录像导出文件未能保存，请检查磁盘后重试'
                    if error:
                        job['error'] = error
                        shutil.rmtree(self.cache / ident, ignore_errors=True)
                    job['status'] = 'failed' if error else 'completed'
                    if job['kind'] == 'clip':
                        self.store.update_job(ident, job['status'], 0 if error else 100, error)
                    del job['process']
            pinned = {j.get('source') for j in self.jobs.values()
                      if 'process' in j or (j['kind'] == 'segment' and now - j['touched'] <= 1800)}
            for ident, job in list(self.jobs.items()):
                if 'process' not in job and ident not in pinned and now - job['touched'] > 1800:
                    shutil.rmtree(self.cache / ident, ignore_errors=True)
                    del self.jobs[ident]

    def status(self, ident):
        with self.lock:
            self.maintain()
            job = self.jobs.get(ident)
            if not job:
                raise APIError('回放缓存已过期，请重新打开录像', 404)
            job['touched'] = time.monotonic()
            state = self._state(ident)
            result = {k: job[k] for k in ('id', 'kind', 'status', 'duration', 'error') if k in job}
            if job['status'] == 'processing':
                stage = {'clip': '正在剪辑', 'segment': '正在准备两分钟片段'}.get(job['kind'], '正在连接摄像机')
                result.update(stage=state.get('stage', stage),
                              percent=state.get('percent'))
            elif job['status'] == 'completed':
                if job['kind'] == 'prepare':
                    result.update(video=f'/api/sd/{ident}/video', download=f'/api/sd/{ident}/full')
                elif job['kind'] == 'source':
                    result['download'] = f'/api/sd/{ident}/full'
                elif job['kind'] == 'segment':
                    source = self.jobs[job['source']]
                    source['touched'] = job['touched']
                    result.update(video=f'/api/sd/{ident}/video', download=f'/api/sd/{ident}/full',
                                  offset=job['offset'], source=source['id'], sourceDuration=source['duration'],
                                  full=f"/api/sd/{source['id']}/full")
                else:
                    result['download'] = f'/api/exports/{ident}/download'
            return result

    def media(self, ident, full):
        with self.lock:
            job = self.status(ident)
            if job['kind'] == 'segment' and job['status'] == 'completed':
                return self.cache / ident / 'clip.mp4', self.jobs[ident]['filename'] if full else None
            if job['kind'] not in ('source', 'prepare') or job['status'] != 'completed' or (job['kind'] == 'source' and not full):
                raise APIError('录像尚未就绪', 409)
            return (self.cache / ident / ('full.mp4' if full else 'preview.mp4'),
                    self.jobs[ident]['filename'] if full else None)

    def clip(self, value):
        ident = value.get('source')
        if not isinstance(ident, str):
            raise APIError('请选择录像')
        start, end = seconds(value.get('start')), seconds(value.get('end'))
        with self.lock:
            source = self.status(ident)
            if source['kind'] not in ('prepare', 'source') or source['status'] != 'completed':
                raise APIError('请先打开录像', 409)
            if not 0 <= start < end <= source['duration'] + .001:
                raise APIError('截取范围必须位于当前录像内，且终点晚于起点')
            job = self._launch({'kind': 'clip', 'source': ident, 'start': start, 'end': end}, source=ident)
            record = self.jobs[ident]
            when = dt.datetime.fromtimestamp(record['stamp'] + start, ZONE)
            second = when.hour * 3600 + when.minute * 60 + when.second + when.microsecond / 1e6
            self.store.create_job(dict(id=job['id'], date=when.date().isoformat(), start=second, end=second + end - start,
                                       filename=f"{record['channel']}_{when:%Y%m%d-%H%M%S}_clip.mp4"))
            return self.status(job['id'])

    def close(self):
        with self.lock:
            self.closed = True
            for viewer in list(self.direct_players):
                self.stop_direct({'viewer': viewer})
            for job in self.jobs.values():
                proc = job.get('process')
                if proc:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    proc.wait()
            self.maintain()
            shutil.rmtree(self.cache, ignore_errors=True)
