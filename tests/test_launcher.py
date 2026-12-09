"""Exercise launcher lifecycle in an isolated temporary checkout and on test ports."""
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import unittest
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parent.parent
HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class LauncherTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='camera launch test ')
        self.project = Path(self.temp.name)
        (self.project / 'scripts').mkdir()
        for name in ('camera.sh', 'start.sh', 'stop.sh', 'status.sh', 'scripts/launch.py', 'scripts/serve.py', 'scripts/media_runner.py'):
            shutil.copy2(ROOT / name, self.project / name)
        shutil.copytree(ROOT / 'backend', self.project / 'backend', ignore=shutil.ignore_patterns('__pycache__'))
        (self.project / 'index.html').write_text('<title>camera launch test</title>')
        with socket.socket() as candidate:
            candidate.bind(('127.0.0.1', 0))
            self.port = candidate.getsockname()[1]

    def run_script(self, name, port=None):
        return subprocess.run(
            [str(self.project / name), '--port', str(self.port if port is None else port)],
            cwd='/tmp', capture_output=True, text=True, timeout=40,
        )

    def request(self, path):
        return HTTP.open(f'http://127.0.0.1:{self.port}{path}', timeout=2)

    def tearDown(self):
        self.run_script('stop.sh')
        self.temp.cleanup()

    def test_start_repeat_status_stop_and_restart_from_another_directory(self):
        started = self.run_script('start.sh')
        self.assertEqual(started.returncode, 0, started.stderr)
        self.assertIn('后台启动', started.stdout)
        with self.request('/__camera_health') as response:
            first = json.load(response)
        with self.request('/') as response:
            self.assertIn(b'camera launch test', response.read())
        again = self.run_script('start.sh')
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertIn('无需重复启动', again.stdout)
        with self.request('/__camera_health') as response:
            self.assertEqual(first, json.load(response))
        self.assertEqual(self.run_script('status.sh').returncode, 0)
        with self.assertRaises(urllib.error.HTTPError) as error:
            self.request(f'/.runtime/camera-{self.port}.json')
        self.assertEqual(error.exception.code, 404)
        self.assertEqual(self.run_script('stop.sh').returncode, 0)
        self.assertEqual(self.run_script('status.sh').returncode, 1)
        self.assertEqual(self.run_script('stop.sh').returncode, 0)
        self.assertEqual(self.run_script('start.sh').returncode, 0)
        with self.request('/__camera_health') as response:
            self.assertNotEqual(first['instance'], json.load(response)['instance'])

    def test_occupied_port_and_stale_pid_never_stop_an_unrelated_process(self):
        with socket.socket() as occupied:
            occupied.bind(('127.0.0.1', self.port))
            occupied.listen(5)
            start = self.run_script('start.sh')
            self.assertEqual(start.returncode, 1)
            self.assertIn('未停止任何已有进程', start.stderr)
            state = self.project / '.runtime' / f'camera-{self.port}.json'
            state.write_text(json.dumps({'pid': os.getpid(), 'instance': 'stale'}))
            stop = self.run_script('stop.sh')
            self.assertEqual(stop.returncode, 0, stop.stderr)
            self.assertFalse(state.exists())
            self.assertEqual(occupied.getsockname()[1], self.port)

    def test_deployment_environment_from_another_directory(self):
        data_dir = self.project / 'camera data'
        env = {**os.environ, 'CAMERA_PORT': str(self.port), 'CAMERA_DATA_DIR': str(data_dir)}
        started = subprocess.run([self.project / 'start.sh'], cwd='/tmp', env=env,
                                 capture_output=True, text=True, timeout=40)
        self.assertEqual(started.returncode, 0, started.stderr)
        self.assertTrue((data_dir / 'camera.sqlite3').is_file())
        with self.request('/__camera_health') as response:
            self.assertEqual(json.load(response)['root'], str(self.project))
        env['CAMERA_PORT'] = 'invalid'
        status = subprocess.run([self.project / 'status.sh', '--port', str(self.port)], cwd='/tmp',
                                env=env, capture_output=True, text=True, timeout=5)
        self.assertEqual(status.returncode, 0, status.stderr)

    def test_wildcard_listener_accepts_interface_ip_and_checks_origin(self):
        started = self.run_script('start.sh')
        self.assertEqual(started.returncode, 0, started.stderr)
        # A second loopback address works on Linux even on hosts without a LAN interface.
        origin = f'http://127.0.0.2:{self.port}'
        endpoint = origin + '/api/rtsp'
        with HTTP.open(urllib.request.Request(endpoint, headers={'Origin': origin}), timeout=2) as response:
            self.assertEqual(len(json.load(response)), 4)
        for headers in ({'Host': f'unrelated.invalid:{self.port}'}, {'Origin': 'http://unrelated.invalid'}):
            with self.assertRaises(urllib.error.HTTPError) as error:
                HTTP.open(urllib.request.Request(endpoint, headers=headers), timeout=2)
            self.assertEqual(error.exception.code, 403)

    def test_invalid_port_is_rejected(self):
        result = self.run_script('start.sh', port=70000)
        self.assertEqual(result.returncode, 2)
        self.assertIn('1–65535', result.stderr)


if __name__ == '__main__':
    unittest.main()
