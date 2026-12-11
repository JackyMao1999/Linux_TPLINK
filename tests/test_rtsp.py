from pathlib import Path
import json
import tempfile
import unittest

from backend.common import APIError
from backend.service import Service


class CameraTests(unittest.TestCase):
    def test_preview_config_survives_restart_without_exposing_address(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            service = Service(root)
            try:
                url = 'rtsp://user:password@example.invalid/stream1'
                service.mutate('PUT', '/api/rtsp/rtsp-1', {'name': '门口', 'url': url})
            finally:
                service.close()
            service = Service(root)
            try:
                channels = service.get('/api/rtsp', {})
                self.assertEqual(channels[0]['name'], '门口')
                self.assertNotIn('password', json.dumps(channels))
                self.assertNotIn('example.invalid', json.dumps(channels))
                self.assertFalse((root / 'recordings').exists())
                with self.assertRaises(APIError):
                    service.mutate('POST', '/api/rtsp/rtsp-1/recording/start', {})
                with self.assertRaises(APIError):
                    service.mutate('POST', '/api/recording/start', {})
            finally:
                service.close()

    def test_edit_saved_connection_without_sending_credentials(self):
        with tempfile.TemporaryDirectory() as directory:
            service = Service(Path(directory))
            try:
                route = '/api/rtsp/rtsp-1'
                def save(**changes):
                    return service.mutate('PUT', route, changes)
                url = 'rtsp://guest:p%40ss@[::1]:8554/path?token=private'
                with self.assertRaises(APIError):
                    save(name='新通道')
                self.assertEqual(save(name='门口', url=url)['quality'], 'custom')
                result = save(name='客厅')
                self.assertNotIn('private', json.dumps(result))
                self.assertEqual(service.store.get_setting('rtsp-1')['url'], url)
                self.assertEqual(save(name='客厅', streamPath='/stream2')['quality'], 'stream2')
                self.assertEqual(service.store.get_setting('rtsp-1')['url'],
                                 'rtsp://guest:p%40ss@[::1]:8554/stream2')
                with self.assertRaises(APIError):
                    save(name='客厅', streamPath='rtsp://another-host')
            finally:
                service.close()

    def test_ptz_single_axis_commands_and_validation(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as directory:
            service = Service(Path(directory))
            self.addCleanup(service.close)
            route = '/api/rtsp/rtsp-1'
            service.mutate('PUT', route, {'name': '门口', 'url': 'rtsp://admin:p%40ss@camera.invalid/stream2&channel=1'})
            status = {'ptz': {'status': {'position_pan': '0.2', 'position_tilt': '-0.4',
                                         'status_pan': 'idle', 'status_tilt': 'idle'}}}
            with patch('scripts.tplink_sd.login', return_value='endpoint') as login, \
                    patch('scripts.tplink_sd.action', return_value=status) as action:
                def move(direction, degrees):
                    return service.mutate('POST', route + '/ptz/move', dict(direction=direction, degrees=degrees))
                for bad in (True, None, 0, 31, -5, 1.2, '5'):
                    with self.assertRaises(APIError):
                        move('up', bad)
                with self.assertRaises(APIError):
                    move('unknown', 5)
                login.assert_not_called()
                info = service.mutate('POST', route + '/ptz/status', {})
                self.assertEqual(info, {'moving': False, 'pan': 0.2, 'tilt': -0.4})
                self.assertEqual(login.call_args.args[1:], ('camera.invalid', 'admin', 'p@ss'))
                for direction, pan, tilt in [('up', 0, 5), ('down', 0, -5), ('left', -5, 0), ('right', 5, 0)]:
                    self.assertTrue(move(direction, 5)['accepted'])
                    self.assertEqual(action.call_args.args[2:], ('ptz', 'angle_relative_move',
                                     {'angle_pan': str(pan), 'angle_tilt': str(tilt)}))
                status['ptz']['status']['status_pan'] = 'moving'
                with self.assertRaises(APIError):
                    move('up', 1)
                self.assertEqual(action.call_args.args[3], 'get_ptz_status')
                action.side_effect = OSError('http://camera.invalid/stok=secret')
                with self.assertRaises(APIError) as error:
                    move('right', 1)
                self.assertNotIn('secret', str(error.exception))

    def test_live_recording_uses_main_stream_and_preserves_lens(self):
        from backend.live import recording_url
        base = 'rtsp://admin:p%40ss@camera.invalid:554'
        for suffix in ('', '&channel=1', '&channel=2', '&channel=2?token=stream2'):
            self.assertEqual(recording_url(base + '/stream2' + suffix), base + '/stream1' + suffix)
        for path in ('/stream1&channel=2', '/stream20', '/custom/stream2?token=abc'):
            self.assertEqual(recording_url(base + path), base + path)

    def test_live_recording_audio_stop_ownership_and_cleanup(self):
        from unittest.mock import patch, Mock
        from backend.live import LiveRecordings
        store = Mock()
        store.get_setting.return_value = {'url': 'rtsp://camera.invalid/stream2&channel=2'}
        recordings = LiveRecordings(store)
        request = {'channel': 'rtsp-2', 'viewer': 'a' * 32}
        with patch('backend.live.executable', return_value='/usr/bin/ffmpeg'), \
                patch('backend.live.media_process') as launch:
            process = launch.return_value
            process.poll.return_value = None
            process.stdin.closed = False
            with recordings.stream(request):
                args = launch.call_args.args[0]
                self.assertIn('rtsp://camera.invalid/stream1&channel=2', args)
                self.assertEqual(args[args.index('-c:v') + 1], 'copy')
                self.assertEqual(args[args.index('-c:a') + 1], 'aac')
                self.assertIn('0:a:0?', args)
                with self.assertRaises(APIError), recordings.stream(request):
                    self.fail('duplicate recording')
                with self.assertRaises(APIError):
                    recordings.stop({**request, 'viewer': 'b' * 32})
                process.stdin.write.assert_not_called()
                recordings.stop(request)
                process.stdin.write.assert_called_once_with(b'q\n')
            self.assertFalse(recordings.active)
            process.kill.assert_called_once()
            process.stdout.close.assert_called_once()
