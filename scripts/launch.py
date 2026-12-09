"""Small, dependency-free launcher for the local camera service."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time
import urllib.request
import uuid

ROOT = Path(__file__).resolve().parent.parent
RUNTIME = ROOT / '.runtime'
# Local requests must not be routed through a configured HTTP proxy.
HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def probe(port):
    try:
        with HTTP.open(f'http://127.0.0.1:{port}/__camera_health', timeout=0.5) as response:
            value = json.loads(response.read(4096))
        if isinstance(value, dict) and value.get('service') == 'tplink-camera' and value.get('root') == str(ROOT):
            return value
    except (OSError, ValueError):
        pass
    return None


def read_state(path):
    try:
        value = json.loads(path.read_text())
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def matches(state, live):
    return bool(live and isinstance(state.get('pid'), int) and state['pid'] > 1
                and state['pid'] == live.get('pid') and state.get('instance')
                and state['instance'] == live.get('instance'))


def start(port, state_path, log_path):
    live = probe(port)
    if live:
        print(f'已在运行，无需重复启动（PID {live["pid"]}）。')
        print(f'本机：http://localhost:{port} · 局域网：http://<服务器IP>:{port}')
        return 0
    try:
        with socket.socket() as check:
            check.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            check.bind(('0.0.0.0', port))
    except OSError as error:
        print(f'无法使用端口 {port}：{error}。未停止任何已有进程。', file=sys.stderr)
        print('可用 ./start.sh --port 4174 指定其他端口。', file=sys.stderr)
        return 1
    state_path.unlink(missing_ok=True)
    instance = uuid.uuid4().hex
    with log_path.open('ab') as log:
        process = subprocess.Popen(
            [sys.executable, '-u', str(ROOT / 'scripts/serve.py'), '--port', str(port), '--instance', instance],
            cwd=ROOT, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    state = {'pid': process.pid, 'instance': instance}
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline and process.poll() is None:
        if matches(state, probe(port)):
            state_path.write_text(json.dumps(state))
            print(f'摄像机服务 已在后台启动（PID {process.pid}）。')
            print(f'本机：http://localhost:{port} · 局域网：http://<服务器IP>:{port}')
            print(f'日志：{log_path}')
            print(f'停止：{ROOT / "stop.sh"}' + (f' --port {port}' if port != 4173 else ''))
            return 0
        time.sleep(0.1)
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            print(f'启动进程仍未退出（PID {process.pid}），请检查日志。', file=sys.stderr)
    print(f'启动失败，日志：{log_path}', file=sys.stderr)
    print(log_path.read_text(errors='replace')[-2000:], file=sys.stderr)
    return 1


def stop(port, state_path):
    state = read_state(state_path)
    live = probe(port)
    if not live:
        # Never signal a PID from a stale file, even when it exists on the machine.
        state_path.unlink(missing_ok=True)
        print(f'端口 {port} 上没有本项目可识别的运行实例；未停止其他进程。')
        return 0
    if not matches(state, live):
        print('此服务不是由本项目启动脚本管理的实例，请在原终端按 Ctrl+C 停止。', file=sys.stderr)
        return 1
    try:
        os.kill(state['pid'], signal.SIGTERM)
    except ProcessLookupError:
        pass
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if not matches(state, probe(port)):
            state_path.unlink(missing_ok=True)
            print(f'摄像机服务 已停止（端口 {port}）。')
            return 0
        time.sleep(0.1)
    print('服务尚未退出，请检查 .runtime 中的日志。', file=sys.stderr)
    return 1


def main():
    parser = argparse.ArgumentParser(description='TP-LINK 摄像机服务启动管理')
    parser.add_argument('action', choices=['start', 'stop', 'status'])
    parser.add_argument('--port', type=int, default=os.environ.get('CAMERA_PORT', '4173'), help='本机端口，默认使用 CAMERA_PORT 或 4173')
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error('端口应为 1–65535')
    os.umask(0o077)
    RUNTIME.mkdir(exist_ok=True)
    state_path = RUNTIME / f'camera-{args.port}.json'
    log_path = RUNTIME / f'camera-{args.port}.log'
    with (RUNTIME / f'camera-{args.port}.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if args.action == 'start':
            return start(args.port, state_path, log_path)
        if args.action == 'stop':
            return stop(args.port, state_path)
        live = probe(args.port)
        if not live:
            print(f'摄像机服务 未运行（端口 {args.port}）。')
            return 1
        managed = matches(read_state(state_path), live)
        print(f'摄像机服务 正在运行（PID {live["pid"]}，{"后台" if managed else "非脚本管理"}）。')
        print(f'本机：http://localhost:{args.port} · 局域网：http://<服务器IP>:{args.port}')
        if managed:
            print(f'日志：{log_path}')
        return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (OSError, KeyboardInterrupt) as error:
        sys.exit(f'操作未完成：{error}')
