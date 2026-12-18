"""Optional standalone diagnostics process. No callbacks in the publication path."""
import os
import re
import sqlite3
import subprocess
import time
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

from .diagnostics import DATABASE, RETENTION, observe, initialize, parse_flag
from .settings import SETTINGS
from . import telemetry

FIFO = Path('/run/cricket-diagnostics/flags')


def publishers(xml, peers=None):
    root = ET.fromstring(xml)
    if root.tag != 'rtmp':
        raise ValueError('unexpected stat response')
    streams = {}
    for app in root.findall('.//application'):
        m = re.fullmatch(r'place([1-9]|1[0-6])', app.findtext('name', ''))
        if not m:
            continue
        place = int(m[1])
        for stream in app.findall('live/stream'):
            client = stream.find('client[publishing]')
            if client is None and stream.find('publishing') is None:
                continue
            age = client.findtext('time') if client is not None else None
            values = (int(age or stream.findtext('time', '0')) / 1000,
                      int(stream.findtext('bytes_in', '0')), int(stream.findtext('bw_in', '0')))
            if place not in streams or values[0] > streams[place][0]:
                streams[place] = values
                if peers is not None and client is not None:
                    peers[place] = telemetry.endpoint(client.findtext('address', ''))
    return streams


def recent_segments(root, now):
    # A playlist may still be served after publishing stops. Check segment writes.
    for place in range(1, 17):
        latest = 0
        for path in (root / f'place{place}').glob('*.ts'):
            try:
                latest = max(latest, path.stat().st_mtime)
            except FileNotFoundError:
                continue
        if now - latest < 7:
            yield place, latest


def parse_sockets(output):
    """ss -Htin state established. Private receiver endpoint statistics."""
    result = []
    port = None
    for line in output.splitlines():
        if ':1935 ' in line:
            m = re.search(r':1935\s+(\S+):(\d+)(?:\s|$)', line)
            port = int(m[2]) if m else None
            ip = telemetry.endpoint(m[1].strip('[]'))[0] if m else None
            if not m or not line[m.end():].strip():
                continue
        if port is not None:
            row = {'port': port, 'ip': ip}
            for key in ('rtt', 'rcv_ooopack', 'data_segs_in', 'bytes_received'):
                m = re.search(r'\b' + key + r':(\d+(?:\.\d+)?)', line)
                row[key] = (float(m[1]) if key == 'rtt' else int(m[1])) if m else None
            result.append(row)
            port = None
    return result


def sockets():
    try:
        output = subprocess.run(['/usr/bin/ss', '-Htin', 'state', 'established', 'sport = :1935'],
                                check=True, capture_output=True, timeout=1, text=True)
        return parse_sockets(output.stdout)
    except (OSError, subprocess.SubprocessError):
        return None


def collect():
    db = sqlite3.connect(DATABASE)
    initialize(db)
    if not FIFO.exists():
        os.mkfifo(FIFO, 0o600)
    if not FIFO.is_fifo():
        raise RuntimeError('invalid flag pipe')
    fd = os.open(FIFO, os.O_RDWR | os.O_NONBLOCK | os.O_NOFOLLOW)
    pending = b''
    cleanup = sample = 0
    while True:
        tick = time.monotonic()
        peers = {}
        try:
            with urllib.request.urlopen(SETTINGS.rtmp_stat_url, timeout=2) as response:
                streams = publishers(response.read(4 * 1024 * 1024), peers)
        except (OSError, ValueError, ET.ParseError):
            streams = None
        now = time.time()
        flags = []
        try:
            chunk = os.read(fd, 65536)
            *lines, pending = (pending + chunk).split(b'\n')
            pending = pending[:1024]
            for line in lines:
                event = parse_flag(line.decode('ascii', 'ignore'))
                if event:
                    flags.append(event)
        except BlockingIOError:
            pass
        observe(db, now, streams, dict(recent_segments(SETTINGS.hls_root, now)), flags)
        if tick >= sample and streams is not None:
            current = sockets()
            with db:
                telemetry.sample(db, now, peers, current)
            sample = tick + 5
        with db:
            telemetry.link_closures(db, now)
        if tick >= cleanup:
            with db:
                db.execute("DELETE FROM points WHERE at < ?", (now - 7 * 86400,))
                db.execute("DELETE FROM sessions WHERE ended < ?", (now - RETENTION,))
                db.execute("DELETE FROM flags WHERE at < ?", (now - RETENTION,))
                db.execute("DELETE FROM flags WHERE rowid <= (SELECT rowid FROM flags ORDER BY rowid DESC LIMIT 1 OFFSET 100000)")
            cleanup = tick + 3600
        time.sleep(max(.1, tick + 1 - time.monotonic()))


if __name__ == '__main__':
    collect()
