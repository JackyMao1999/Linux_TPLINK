"""Stream an authenticated recording as fragmented MP4 through bounded Linux pipes."""
from contextlib import ExitStack
import json
import os
import struct
import subprocess
import sys

from backend.common import executable
from scripts.tplink_sd import receive_packets, recording_session


def rtp_input(fd, track):
    encoding, rate = ('H265', 90000) if track == 'video' else ('PCMA', 8000)
    caps = f'application/x-rtp-stream,media={track},encoding-name={encoding},clock-rate={rate}'
    return ['fdsrc', f'fd={fd}', '!', caps, '!', 'rtpstreamdepay', '!', 'rtpjitterbuffer',
            'mode=none', 'latency=0', '!', 'rtph265depay' if track == 'video' else 'rtppcmadepay', '!']


def dimensions(packets):
    sample = b''.join(packet for track, packet in packets if track == 'video')
    cmd = ['gst-launch-1.0', '-q', *rtp_input(0, 'video'), 'video/x-h265,stream-format=byte-stream,alignment=au',
           '!', 'fdsink', 'fd=1']
    raw = subprocess.run(cmd, input=sample, stdout=subprocess.PIPE, check=True, timeout=10).stdout
    probe = subprocess.run([executable('ffprobe'), '-v', 'error', '-f', 'hevc', '-show_entries',
                            'stream=width,height', '-of', 'csv=p=0', 'pipe:0'], input=raw,
                           stdout=subprocess.PIPE, timeout=10)
    if probe.returncode or not probe.stdout.strip():
        return 0, 0
    return tuple(map(int, probe.stdout.strip().split(b',')))


def pipeline(stack, width, height):
    writers, readers = {}, {}
    for name in ('video', 'audio'):
        rd, wr = os.pipe()
        readers[name] = stack.enter_context(os.fdopen(rd, 'rb', buffering=0))
        writers[name] = stack.enter_context(os.fdopen(wr, 'wb'))

    dims = f'caps=video/x-h265,width=(int){width},height=(int){height}'
    gst = ['gst-launch-1.0', '-q', 'matroskamux', 'name=mux', 'streamable=true', '!', 'fdsink', 'fd=1',
           *rtp_input(readers['video'].fileno(), 'video'), 'video/x-h265,stream-format=hvc1,alignment=au',
           '!', 'capssetter', dims, '!', 'queue', '!', 'mux.',
           *rtp_input(readers['audio'].fileno(), 'audio'), 'alawdec', '!', 'queue', '!', 'mux.']
    mux = subprocess.Popen(gst, stdout=subprocess.PIPE, pass_fds=tuple(r.fileno() for r in readers.values()))
    stack.callback(terminate, mux)
    for reader in readers.values():
        reader.close()
    ffmpeg = [executable('ffmpeg'), '-nostdin', '-v', 'error', '-f', 'matroska', '-analyzeduration', '300000',
              '-probesize', '512k', '-re', '-i', 'pipe:0', '-map', '0:v:0', '-map', '0:a:0',
              '-vf', "scale=w='min(iw,1280)':h=-2", '-c:v', 'libx264', '-threads', '2', '-pix_fmt', 'yuv420p',
              '-profile:v', 'baseline', '-preset', 'veryfast', '-tune', 'zerolatency', '-crf', '23',
              '-force_key_frames', 'expr:gte(t,n_forced*1)', '-c:a', 'aac', '-ar', '48000',
              '-movflags', '+empty_moov+frag_keyframe+default_base_moof', '-flush_packets', '1', '-f', 'mp4', 'pipe:1']
    try:
        encoder = subprocess.Popen(ffmpeg, stdin=mux.stdout)
        stack.callback(terminate, encoder)
    finally:
        mux.stdout.close()
    return writers, mux, encoder


def terminate(proc):
    if proc.poll() is None:
        proc.kill()
    proc.wait()


def stream(spec):
    # Buffer the initial access unit to read its real dimensions before starting the muxer.
    pending, size, frames = [], 0, 0
    writers = {}
    with ExitStack() as stack:
        def packet(track, data):
            nonlocal size, frames, writers, mux, encoder
            framed = struct.pack('!H', len(data)) + data
            if writers:
                writers[track].write(framed)
                return
            size += len(framed)
            if size > 8 * 1024 * 1024:
                raise ValueError('录像开头缺少可解码的关键帧')
            pending.append((track, framed))
            if track != 'video' or not data[1] & 128:
                return
            frames += 1
            if frames != 1 and frames % 8:
                return
            width, height = dimensions(pending)
            if width > 0 and height > 0:
                writers, mux, encoder = pipeline(stack, width, height)
                for name, buf in pending:
                    writers[name].write(buf)
                pending.clear()

        mux = encoder = None
        with recording_session(spec['account'], spec['item']) as session:
            receive_packets(*session, spec['item'], packet)
        if not writers:
            raise ValueError('录像缺少可解码的视频')
        for writer in writers.values():
            writer.close()
        if mux.wait() or encoder.wait():
            raise ValueError('回放转码失败')


if __name__ == '__main__':
    stream(json.load(sys.stdin))
