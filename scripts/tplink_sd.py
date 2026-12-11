"""List and download SD recordings from a TL-IPC45AW-DOUBLE-STREAM on Linux."""
import argparse
import base64
import getpass
import hashlib
import json
import os
import re
import socket
import sqlite3
import struct
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import ExitStack, contextmanager
from datetime import date, datetime, timedelta
from itertools import zip_longest
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit
from zoneinfo import ZoneInfo

import requests
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from requests.utils import parse_dict_header


LOCAL = ZoneInfo("Asia/Shanghai")


def credentials(host, channel, username):
    if channel is None:
        return username, getpass.getpass(f"{username}@{host} 设备密码: ")
    db = Path(__file__).resolve().parents[1] / "data/luma.sqlite3"
    if not db.exists():
        db = db.with_name("camera.sqlite3")
    with sqlite3.connect(db.as_uri() + "?mode=ro", uri=True) as conn:
        row = conn.execute("SELECT value FROM settings WHERE key=?", (channel,)).fetchone()
    addr = urlsplit(json.loads(row[0])["url"]) if row else None
    if not addr or addr.scheme != "rtsp" or addr.hostname != host or not addr.username or not addr.password:
        raise ValueError("指定通道没有这台摄像机的账号")
    return unquote(addr.username), unquote(addr.password)


def checked(result, operation):
    if result.get("error_code") != 0:
        raise ValueError(f"{operation} 失败，设备错误码 {result.get('error_code')}")
    return result


def device_public_key(der):
    # TL-IPC45AW omits the leading zero of its 1024-bit RSA modulus. Strict
    # DER readers interpret that as a negative integer. Match only this layout.
    prefix = bytes.fromhex("30819e300d06092a864886f70d010101050003818c00308188028180")
    exponent = bytes.fromhex("0203010001")
    if (len(der) == len(prefix) + 128 + len(exponent) and der.startswith(prefix)
            and der.endswith(exponent) and der[len(prefix)] & 0x80):
        modulus = int.from_bytes(der[len(prefix):-len(exponent)], "big")
        return rsa.RSAPublicNumbers(65537, modulus).public_key()
    return serialization.load_der_public_key(der)


def login(http, host, username, password):
    base = f"http://{host}"

    def resource(path, expected=(200,)):
        response = http.get(base + path, timeout=8, allow_redirects=False)
        if response.status_code not in expected:
            raise ValueError(f"读取登录资源失败，HTTP {response.status_code}")
        return response

    challenge = resource("/pc/Content.htm", (200, 401)).json()["data"]
    if "2" not in challenge["encrypt_type"]:
        raise ValueError("设备未提供已验证的 RSA 登录方式")
    script = resource("/web-static/dynaform/class.js").text
    params = re.search(r'this\.orgAuthPwd=function\(a\)\{return this\.securityEncode\(a,"([^"]+)","([^"]+)"', script)
    if not params:
        raise ValueError("设备登录表单与已验证的固件不同")
    salt, alphabet = params.groups()
    units = struct.iter_unpack("<H", password.encode("utf-16-le"))
    pairs = zip_longest((u for u, in units), map(ord, salt), fillvalue=187)
    encoded = "".join(alphabet[(a ^ b) % len(alphabet)] for a, b in pairs)
    key = unquote(challenge["key"]).replace("-----BEGIN PUBLIC KEY-----", "").replace("-----END PUBLIC KEY-----", "")
    public_key = device_public_key(base64.b64decode(key))
    proof = public_key.encrypt((encoded + ":" + unquote(challenge["nonce"])).encode(), padding.PKCS1v15())
    form = {"username": username, "password": base64.b64encode(proof).decode(), "encrypt_type": "2"}
    reply = http.post(base + "/", json={"method": "do", "login": form}, timeout=8, allow_redirects=False)
    result = checked(reply.json(), "登录")
    return base + "/stok=" + quote(unquote(result["stok"]), safe="") + "/ds"


def action(http, endpoint, module, name, args):
    reply = http.post(endpoint, json={"method": "do", module: {name: args}}, timeout=12, allow_redirects=False)
    return checked(reply.json(), name)


def file_page(http, endpoint, user_id, start, end, offset, batch, events):
    args = {"channel": [0], "user_id": user_id, "start_time": str(start), "end_time": str(end),
            "event_type": list(events), "media_type": [0], "start_index": offset, "max_num": batch}
    page = action(http, endpoint, "media", "get_media_list", args)["media"]
    rows = [dict(file_id=file_id, start=int(page["start_time"][i]), end=int(page["end_time"][i]),
                 size=int(page["size"][i]), event=int(page["event_type"][i]))
            for i, file_id in enumerate(page.get("file_id", []))]
    return rows, int(page["total_num"])


def files(http, endpoint, user_id, start, end, batch=32, events=range(1, 65)):
    offset = 0
    while True:
        rows, total = file_page(http, endpoint, user_id, start, end, offset, batch, events)
        yield from rows
        offset += len(rows)
        if not rows or offset >= total:
            return


def digest(challenge, uri, user, password):
    scheme, fields = challenge.split(" ", 1)
    d = parse_dict_header(fields)
    if scheme.lower() != "digest" or d.get("algorithm", "MD5").upper() != "MD5":
        raise ValueError("设备媒体认证方式与已验证的固件不同")

    def md5(value):
        return hashlib.md5(value.encode()).hexdigest()

    ha1 = md5(f"{user}:{d['realm']}:{password}")
    ha2 = md5(f"MULTITRANS:{uri}")
    values = {"username": user, "realm": d["realm"], "nonce": d["nonce"], "uri": uri}
    suffix = ""
    if "qop" in d:
        if "auth" not in [q.strip() for q in d["qop"].split(",")]:
            raise ValueError("不支持的媒体认证 qop")
        cn = uuid.uuid4().hex[:16]
        values["response"] = md5(f"{ha1}:{d['nonce']}:00000001:{cn}:auth:{ha2}")
        suffix = f', qop=auth, nc=00000001, cnonce="{cn}"'
    else:
        values["response"] = md5(f"{ha1}:{d['nonce']}:{ha2}")
    if "opaque" in d:
        values["opaque"] = d["opaque"]
    return "Digest " + ", ".join(f"{k}={json.dumps(v)}" for k, v in values.items()) + suffix


def read_exact(reader, n):
    data = reader.read(n)
    if len(data) != n:
        raise EOFError("媒体连接提前关闭")
    return data


def rtsp_reply(reader, first=b""):
    line = first + reader.readline(4096)
    if not line.startswith(b"RTSP/1.0 "):
        raise ValueError("媒体服务未返回 RTSP 响应")
    headers = {}
    for _ in range(64):
        line_header = reader.readline(8192)
        if line_header == b"\r\n":
            break
        key, separator, value = line_header.partition(b":")
        if not separator:
            raise ValueError("媒体响应头不完整")
        headers[key.decode("ascii").lower()] = value.decode("latin-1").strip()
    else:
        raise ValueError("媒体响应头过长")
    size = int(headers.get("content-length", 0))
    if not 0 <= size <= 1048576:
        raise ValueError("媒体控制消息长度异常")
    return int(line.split()[1]), headers, read_exact(reader, size)


class MediaStream:
    """Read interleaved RTP and RTSP, including replies embedded in camera notices."""

    def __init__(self, reader, on_frame, on_reply):
        self.reader = reader
        self.on_frame = on_frame
        self.on_reply = on_reply
        self.pending = b""
        self.depth = 0

    def raw(self, count):
        prefix = self.pending[:count]
        self.pending = self.pending[len(prefix):]
        return prefix + read_exact(self.reader, count - len(prefix))

    def dispatch(self, char):
        if char == b"$":
            channel, size = struct.unpack("!BH", self.raw(3))
            self.on_frame(channel, self.raw(size))
            return True
        if char != b"R":
            return False
        # A camera acknowledgement can split even a JSON string or a header name.
        # Preserve ordinary 'R' characters and lookahead on a partial match.
        prefix = bytearray()
        for expected in b"TSP/1.0 ":
            prefix.extend(self.raw(1))
            if prefix[-1] != expected:
                self.pending = bytes(prefix) + self.pending
                return False
        if self.depth >= 8:
            raise ValueError("媒体控制响应嵌套异常")
        self.depth += 1
        try:
            self.on_reply(*rtsp_reply(self, b"RTSP/1.0 "))
        finally:
            self.depth -= 1
        return True

    def _control(self, limit, line):
        buf = bytearray()
        while len(buf) < limit:
            char = self.raw(1)
            if self.dispatch(char):
                continue
            buf.extend(char)
            if line and char == b"\n":
                break
        return bytes(buf)

    def read(self, size):
        return self._control(size, False)

    def readline(self, limit):
        return self._control(limit, True)

    def receive_one(self):
        if not self.dispatch(self.raw(1)):
            raise ValueError("媒体数据包边界异常")


@contextmanager
def recording_session(account, item):
    host, user, password = account
    with requests.Session() as http:
        http.trust_env = False
        endpoint = login(http, host, user, password)
        uid = int(action(http, endpoint, "system", "get_user_id", {})["user_id"])
        matches = files(http, endpoint, uid, item["start"], item["end"], events=[item["event"]])
        if not any(entry == item for entry in matches):
            raise ValueError("SD 卡上的录像已变化，请刷新列表")
        yield host, (user, password), uid


def receive_packets(host, creds, user_id, item, on_packet):
    uri = f"rtsp://{host}/multitrans"
    sock = socket.create_connection((host, 554), timeout=12)
    with sock, sock.makefile("rb") as reader:
        seq = 0
        client = str(uuid.uuid4())

        def write_request(headers, body=None, method="MULTITRANS"):
            nonlocal seq
            data = json.dumps(body).encode() if body else b""
            h = {"CSeq": seq, "X-Client-UUID": client, **headers}
            seq += 1
            if data:
                h.update({"Content-Type": "application/json", "Content-Length": len(data)})
            hdr = "".join(f"{k}: {v}\r\n" for k, v in h.items())
            sock.sendall(f"{method} {uri} RTSP/1.0\r\n{hdr}\r\n".encode() + data)

        def send(headers, body=None):
            write_request(headers, body)
            return rtsp_reply(reader)

        status, hdr, _ = send({})
        if status == 401:
            status, hdr, _ = send({"Authorization": digest(hdr["www-authenticate"], uri, *creds)})
        if status != 200:
            raise ValueError(f"媒体登录失败，RTSP {status}")
        args = {"client_id": user_id, "channels": [0], "media_type": 0, "file_id": item["file_id"],
                "event_type": [str(item["event"])], "start_time": str(item["start"]), "end_time": str(item["end"])}
        request = {"type": "request", "seq": 1, "params": {"method": "get", "download": args}}
        session = {"Session": hdr["session"].split(";")[0]}
        status, _, msg = send({**session, "X-Data-Window-Size": "200"}, request)
        if status != 200:
            raise ValueError(f"下载失败，RTSP {status}")
        params = checked(json.loads(msg)["params"], "开始下载")
        config = params["av_config"][0]
        if config["video_codec"] != "H265" or config["audio_codec"] != "G711alaw":
            raise ValueError("此工具的 MP4 封装当前支持 H265 + G711alaw")
        ids = [int(i) for i in params["interleaved"][0]["interleaved_id"].split("-")]
        tracks = dict(zip(ids, ("video", "audio")))
        payload_types = {}

        def save_frame(channel, packet):
            if channel not in tracks:
                return
            if len(packet) < 12 or packet[0] >> 6 != 2:
                raise ValueError("设备返回无效的 RTP 包")
            name = tracks[channel]
            payload_types[name] = packet[1] & 127
            on_packet(name, packet)

        finished = False

        def handle_reply(status, headers, msg):
            nonlocal finished
            if status >= 400:
                raise ValueError(f"媒体传输失败，RTSP {status}")
            notice = json.loads(msg).get("params", {}) if msg else {}
            event = notice.get("event_type")
            if event == "stream_sequence":
                write_request({**session, "X-Session-Id": params["session_id"],
                               "X-Data-Received": str(notice["sequence"])})
            elif event == "internal_error":
                raise ValueError(f"设备下载出错 {notice.get('error_code')}")
            elif event == "stream_status":
                if notice.get("status") == "finished":
                    finished = True
                if notice.get("status") == "no_data":
                    raise ValueError("设备报告所选录像无数据")

        # Acknowledge each camera transfer window; avoid extra requests during a busy stream.
        stream = MediaStream(reader, save_frame, handle_reply)
        sock.settimeout(60)
        while not finished:
            stream.receive_one()
        if payload_types.keys() != {"audio", "video"}:
            raise ValueError("下载结束时缺少音频或视频")
        return payload_types


def receive(directory, host, creds, user_id, item, progress=None):
    with ExitStack() as stack:
        tracks = {name: stack.enter_context((directory / name).open("wb")) for name in ("video", "audio")}
        report = time.monotonic() + 4

        def write_packet(name, packet):
            nonlocal report
            tracks[name].write(struct.pack("!H", len(packet)) + packet)
            if progress and time.monotonic() >= report:
                progress(sum(out.tell() for out in tracks.values()))
                report = time.monotonic() + 4

        return receive_packets(host, creds, user_id, item, write_packet)


def remux(directory, payloads, output):
    def source(track, encoding, rate):
        caps = f"application/x-rtp-stream,media={track},encoding-name={encoding},clock-rate={rate},payload={payloads[track]}"
        return ["filesrc", f"location={directory / track}", "!", caps, "!", "rtpstreamdepay", "!",
                "rtpjitterbuffer", "mode=none", "latency=0", "!"]

    gst = ["gst-launch-1.0", "-q"]
    video = source("video", "H265", 90000) + ["rtph265depay", "!"]
    raw = directory / "video.h265"
    subprocess.run(gst + video + ["video/x-h265,stream-format=byte-stream,alignment=au", "!",
                                 "filesink", f"location={raw}"], check=True)
    probe = subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                                     "stream=width,height", "-of", "json", raw])
    stream = json.loads(probe)["streams"][0]
    dims = f"caps=video/x-h265,width=(int){stream['width']},height=(int){stream['height']}"
    mkv = directory / "timed.mkv"
    subprocess.run(gst + ["matroskamux", "name=mux", "!", "filesink", f"location={mkv}"] + video +
                   ["video/x-h265,stream-format=hvc1,alignment=au", "!", "capssetter", dims, "!", "queue", "!", "mux."] +
                   source("audio", "PCMA", 8000) + ["rtppcmadepay", "!", "alawdec", "!", "queue", "!", "mux."], check=True)
    mp4 = directory / "verified.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-xerror", "-i", mkv, "-map", "0:v:0", "-map", "0:a:0",
                    "-c:v", "copy", "-tag:v", "hvc1", "-c:a", "aac", "-movflags", "+faststart", mp4], check=True)
    subprocess.run(["ffmpeg", "-v", "error", "-xerror", "-i", mp4, "-map", "0:v:0", "-map", "0:a:0",
                    "-f", "null", "-"], check=True)
    os.link(mp4, output)  # Publish only a complete MP4, without replacing an existing file.


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--host", default="192.168.11.192")
    ap.add_argument("--user", default="admin")
    ap.add_argument("--project-channel", help="use this project's saved account for the same host")
    sub = ap.add_subparsers(dest="command", required=True)
    listing = sub.add_parser("list")
    listing.add_argument("--date", type=date.fromisoformat, required=True)
    listing.add_argument("--limit", type=int, default=20)
    download = sub.add_parser("download")
    download.add_argument("--at", type=datetime.fromisoformat, required=True, help="time inside the recording (Asia/Shanghai)")
    download.add_argument("--file-id", required=True)
    download.add_argument("--output", type=Path, required=True)
    args = ap.parse_args()
    if args.command == "download" and args.output.exists():
        ap.error("输出文件已存在")
    if args.command == "list" and args.limit < 1:
        ap.error("--limit 应为正整数")
    creds = credentials(args.host, args.project_channel, args.user)
    with requests.Session() as http:
        http.trust_env = False
        endpoint = login(http, args.host, *creds)
        uid = int(action(http, endpoint, "system", "get_user_id", {})["user_id"])
        if args.command == "list":
            start = datetime.combine(args.date, datetime.min.time(), LOCAL)
            end = start + timedelta(days=1) - timedelta(seconds=1)
            for n, item in enumerate(files(http, endpoint, uid, int(start.timestamp()), int(end.timestamp())), 1):
                times = [datetime.fromtimestamp(item[k], LOCAL).isoformat() for k in ("start", "end")]
                print(item["file_id"], *times, item["size"], sep="\t")
                if n == args.limit:
                    break
            return
        moment = args.at if args.at.tzinfo else args.at.replace(tzinfo=LOCAL)
        point = int(moment.timestamp())
        match = next((i for i in files(http, endpoint, uid, point, point + 1) if i["file_id"] == args.file_id), None)
        if not match:
            raise ValueError("所选时间的录像索引中没有这个文件 ID")
        # The camera binds its transfer cursor to the most recent media query for this user ID.
        match = next((i for i in files(http, endpoint, uid, match["start"], match["end"], events=[match["event"]])
                      if i["file_id"] == args.file_id), None)
        if not match:
            raise ValueError("该录像已从卡内索引移除")
        with tempfile.TemporaryDirectory(dir=args.output.resolve().parent) as tmp:
            work = Path(tmp)
            payloads = receive(work, args.host, creds, uid, match)
            remux(work, payloads, args.output)
        print(args.output.resolve())


if __name__ == "__main__":
    try:
        main()
    except requests.RequestException:
        sys.exit("相机 HTTP 请求失败")
    except (EOFError, OSError, ValueError, KeyError, subprocess.CalledProcessError) as exc:
        sys.exit(str(exc))
