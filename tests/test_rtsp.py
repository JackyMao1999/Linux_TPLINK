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
