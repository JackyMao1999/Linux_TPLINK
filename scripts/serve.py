"""Serve the TP-LINK camera client on all IPv4 interfaces."""
import argparse
from pathlib import Path
import os
import signal
import sys
import uuid

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend.common import APIError
from backend.http import Server, Handler
from backend.service import Service


def main():
    parser = argparse.ArgumentParser(description='TP-LINK 摄像机客户端')
    parser.add_argument('--port', type=int, default=os.environ.get('CAMERA_PORT', '4173'))
    parser.add_argument('--instance', default=uuid.uuid4().hex)
    parser.add_argument('--data-dir', type=Path, default=os.environ.get('CAMERA_DATA_DIR', ROOT / 'data'))
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error('端口应为 1–65535')
    os.umask(0o077)
    try:
        server = Server(('0.0.0.0', args.port), Handler)
        service = Service(args.data_dir.resolve())
    except (OSError, APIError) as error:
        parser.exit(1, f'无法启动服务：{error}\n')
    server.service, server.instance, server.root = service, args.instance, ROOT

    def stop(_signum, _frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)
    print(f'监听：0.0.0.0:{args.port} · 数据：{service.store.root}', flush=True)
    try:
        server.serve_forever(poll_interval=.2)
    except KeyboardInterrupt:
        pass
    finally:
        server.stopping = True
        service.close()
        server.server_close()
        print('摄像机服务已停止。', flush=True)


if __name__ == '__main__':
    main()
