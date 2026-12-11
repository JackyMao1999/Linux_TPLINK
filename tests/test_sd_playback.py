"""Regression coverage for SD file identity, clip boundaries and cache lifetime."""
import io
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from backend.common import APIError
from backend.sd import SDPlayback
from backend.storage import Store


class DeviceKeyTests(unittest.TestCase):
    def test_camera_modulus_and_standard_der(self):
        from cryptography.hazmat.primitives import serialization
        from scripts.tplink_sd import device_public_key

        prefix = bytes.fromhex('30819e300d06092a864886f70d010101050003818c00308188028180')
        modulus = bytes.fromhex('c4' + 'ab' * 127)
        key = device_public_key(prefix + modulus + bytes.fromhex('0203010001'))
        self.assertEqual(key.public_numbers().n, int.from_bytes(modulus, 'big'))
        self.assertEqual(key.public_numbers().e, 65537)
        standard = key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        self.assertEqual(device_public_key(standard).public_numbers(), key.public_numbers())
        with self.assertRaises(ValueError):
            device_public_key(prefix + modulus)


class SDPlaybackTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.temp.name))
        self.sd = SDPlayback(self.store)
        self.ident = 'a' * 32
        self.item = dict(file_id='00010000300001', start=1796227559, end=1796227573, size=3599191, event=2)
        self.source = 'rtsp://admin:example@192.0.2.1/stream1'
        self.store.save_setting('rtsp-1', {'url': self.source})
        self.job = dict(id=self.ident, kind='prepare', channel='rtsp-1', stamp=self.item['start'],
                        duration=14.72, status='completed', filename='test.mp4', touched=time.monotonic(),
                        token=self.sd.signature('rtsp-1', self.source, self.item))
        self.sd.jobs[self.ident] = self.job
        (self.sd.cache / self.ident).mkdir()

    def tearDown(self):
        self.sd.close()
        self.store.close()
        self.temp.cleanup()

    def test_direct_playback_validates_recording_and_releases_worker_without_cache(self):
        viewer = 'e' * 32
        payload = dict(channel='rtsp-1', viewer=viewer, item=self.item, token=self.job['token'])
        before = list(self.sd.cache.iterdir())
        worker = Mock(stdin=io.BytesIO(), stdout=io.BytesIO(), pid=123)
        worker.poll.return_value = None
        with patch('backend.sd.media_process', return_value=worker) as launch, patch('backend.sd.os.killpg') as kill:
            with self.assertRaises(APIError), self.sd.direct(dict(payload, item=dict(self.item, size=42))):
                self.fail('unsigned recording accepted')
            launch.assert_not_called()
            with self.sd.direct(payload) as active:
                self.assertIs(active, worker)
                with self.assertRaises(APIError), self.sd.direct(payload):
                    self.fail('duplicate viewer accepted')
                self.sd.stop_direct({'viewer': viewer})
            self.assertFalse(self.sd.direct_players)
            self.assertTrue(worker.stdout.closed)
            kill.assert_called_once()
            launch.assert_called_once()
            self.assertEqual(before, list(self.sd.cache.iterdir()))

    def test_cached_recording_is_bound_to_device_and_index(self):
        payload = dict(channel='rtsp-1', item=self.item, token=self.job['token'])
        self.assertEqual(self.sd.prepare(payload)['id'], self.ident)
        with self.assertRaises(APIError):
            self.sd.prepare(dict(payload, item=dict(self.item, file_id='another')))
        self.store.save_setting('rtsp-1', {'url': self.source.replace('192.0.2.1', '192.0.2.2')})
        with self.assertRaises(APIError):
            self.sd.prepare(payload)

    def test_clip_rejects_invalid_ranges_before_starting_worker(self):
        for start, end in [(-1, 2), (2, 2), (5, 2), (2, 15), (False, 4), (float('nan'), 4)]:
            with self.subTest(start=start, end=end), self.assertRaises(APIError):
                self.sd.clip(dict(source=self.ident, start=start, end=end))

    def test_cache_expires_but_preserves_source_of_active_export(self):
        self.job['touched'] -= 3600
        clip = 'b' * 32
        worker = Mock()
        worker.poll.return_value = None
        self.sd.jobs[clip] = dict(id=clip, kind='clip', source=self.ident, process=worker, touched=time.monotonic())
        self.sd.maintain()
        self.assertIn(self.ident, self.sd.jobs)
        del self.sd.jobs[clip]
        self.sd.maintain()
        with self.assertRaises(APIError):
            self.sd.media(self.ident, False)
        self.assertFalse((self.sd.cache / self.ident).exists())

    def test_segment_consent_and_signed_bounds(self):
        request = dict(channel='rtsp-1', item=self.item, token=self.job['token'], at=self.item['start'])
        self.sd.jobs.clear()
        self.assertEqual(self.sd.segment(request), {'status': 'confirmation', 'bytes': self.item['size']})
        self.assertEqual(self.sd.jobs, {})
        for at in (None, False, self.item['start'] - 1, self.item['end']):
            with self.subTest(at=at), self.assertRaises(APIError):
                self.sd.segment(dict(request, at=at))
        with self.assertRaises(APIError):
            self.sd.segment(dict(request, item=dict(self.item, end=self.item['end'] + 1)))

    def test_segment_windows_and_reuse(self):
        item = dict(self.item, end=self.item['start'] + 1111)
        token = self.sd.signature('rtsp-1', self.source, item)
        self.job.update(kind='source', duration=1111.2, token=token)
        def launch(spec, **meta):
            ident = f"{int(spec['start'] + 1):032x}"
            job = dict(meta, id=ident, kind='segment', status='completed', touched=time.monotonic(),
                       duration=spec['end'] - spec['start'])
            self.sd.jobs[ident] = job
            return job
        def seek(offset):
            return self.sd.segment(dict(channel='rtsp-1', item=item, token=token, at=item['start'] + offset))
        with patch.object(self.sd, '_launch', side_effect=launch) as worker:
            parts = [seek(offset) for offset in range(0, 1111, 120)]
            self.assertEqual([p['offset'] for p in parts], list(range(0, 1111, 120)))
            self.assertEqual([p['duration'] for p in parts[:-1]], [120] * 9)
            self.assertAlmostEqual(parts[-1]['duration'], 31.2)
            self.assertEqual(seek(330), parts[2])
            self.assertEqual(worker.call_count, 10)
            path, name = self.sd.media(parts[2]['id'], True)
            self.assertEqual(path.name, 'clip.mp4')
            self.assertTrue(name.startswith('rtsp-1_') and name.endswith('.mp4'))
            self.assertEqual(parts[2]['source'], self.ident)

    def test_only_confirmed_source_is_launched_and_shared(self):
        self.sd.jobs.clear()
        self.job.update(kind='source', status='processing')
        request = dict(channel='rtsp-1', item=self.item, token=self.job['token'], at=self.item['start'])
        def start_download(spec, **meta):
            self.sd.jobs[self.ident] = self.job
            return self.job
        with patch.object(self.sd, '_launch', side_effect=start_download) as worker:
            self.assertEqual(self.sd.segment(request)['status'], 'confirmation')
            worker.assert_not_called()
            first = self.sd.segment(dict(request, cache=True))
            second = self.sd.segment(dict(request, at=self.item['start'] + 5))
            self.assertEqual(first['id'], second['id'])
            self.assertEqual(worker.call_count, 1)

    def test_cached_segment_keeps_its_source_until_both_expire(self):
        self.job.update(kind='source', touched=time.monotonic() - 2000)
        seg = 'c' * 32
        self.sd.jobs[seg] = dict(id=seg, source=self.ident, kind='segment', status='completed',
                                 duration=10, offset=0, filename='part.mp4', touched=time.monotonic())
        self.sd.maintain()
        self.assertIn(self.ident, self.sd.jobs)
        self.assertEqual(self.sd.status(seg)['sourceDuration'], self.job['duration'])
        for job in self.sd.jobs.values():
            job['touched'] -= 1900
        self.sd.maintain()
        self.assertFalse(self.sd.jobs)


class TransferFramingTests(unittest.TestCase):
    def test_embedded_frames_preserve_control_headers_payload_and_following_packet(self):
        from io import BytesIO
        from scripts.tplink_sd import MediaStream

        frame = b'$\x00\x00\x05\x80\xff\n$\x00'
        ack = b'RTSP/1.0 200 OK\r\nCSeq: 133\r\n\r\n'
        body = b'{"event":"Report"}'
        reader = BytesIO(b'RTSP/1.0 200 OK\r\nCSeq: 1\r\nContent-Len' + frame +
                         b'gth: 18\r\n\r\n{"ev' + ack + b'ent":"R' + frame + b'eport"}' + frame)
        received, replies = [], []
        stream = MediaStream(reader, lambda channel, packet: received.append((channel, packet)),
                             lambda status, headers, data: replies.append((status, headers['cseq'], data)))
        stream.receive_one()
        stream.receive_one()
        self.assertEqual(replies, [(200, '133', b''), (200, '1', body)])
        self.assertEqual(received, [(0, frame[4:])] * 3)


class EncodedSegmentTests(unittest.TestCase):
    def test_tail_has_only_remaining_video_and_audio(self):
        import json
        import subprocess
        from backend.common import executable
        from backend.sd_worker import clip
        ffmpeg, ffprobe = executable('ffmpeg'), executable('ffprobe')
        if not ffmpeg or not ffprobe:
            self.skipTest('media tools unavailable')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, segment = root / 'source', root / 'segment'
            source.mkdir()
            segment.mkdir()
            subprocess.run([ffmpeg, '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=s=64x48:r=10',
                            '-f', 'lavfi', '-i', 'sine=r=8000', '-t', '122.5', '-c:v', 'libx264',
                            '-preset', 'ultrafast', '-c:a', 'aac', source / 'full.mp4'], check=True)
            clip(segment, dict(kind='segment', source='source', start=120, end=122.5))
            streams = json.loads(subprocess.check_output([ffprobe, '-v', 'error', '-show_streams',
                                 '-of', 'json', segment / 'clip.mp4']))['streams']
            self.assertEqual([s['codec_name'] for s in streams], ['h264', 'aac'])
            for stream in streams:
                self.assertAlmostEqual(float(stream['start_time']), 0, delta=.1)
                self.assertAlmostEqual(float(stream['duration']), 2.5, delta=.1)
