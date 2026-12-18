"""One writer, short read-only HTTP queries. All timestamps are Unix UTC."""
import re
import sqlite3
import json
from contextlib import closing
from pathlib import Path

DATABASE = Path("/var/lib/cricket-diagnostics/history.sqlite3")

WINDOWS = (1, 24, 168)
RETURN_LIMIT = 60
RETENTION = 30 * 86400


def initialize(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS sessions(
            id INTEGER PRIMARY KEY, place INTEGER, started REAL, seen REAL,
            ended REAL, reason TEXT, received INTEGER, bitrate INTEGER,
            gap REAL, source TEXT);
        CREATE UNIQUE INDEX IF NOT EXISTS one_live ON sessions(place)
            WHERE ended IS NULL;
        CREATE INDEX IF NOT EXISTS by_end ON sessions(ended);
        CREATE TABLE IF NOT EXISTS heartbeat(
            id INTEGER PRIMARY KEY, at REAL, xml_ok INTEGER);
        CREATE TABLE IF NOT EXISTS tcp_snapshot(
            id INTEGER PRIMARY KEY, at REAL, rows_json TEXT);
        CREATE TABLE IF NOT EXISTS flags(
            at REAL, port INTEGER, direction TEXT, flag TEXT);
        CREATE INDEX IF NOT EXISTS flag_time ON flags(at);
    """)


def parse_flag(line):
    """Only keep transport metadata. Input is tcpdump -tt -nn on one interface."""
    m = re.match(r'^(\d+\.\d+) IP (?:\d+\.){4}(\d+) > (?:\d+\.){4}(\d+): Flags \[([SFR])', line)
    if not m:
        return None
    stamp, src, dst, flag = m.groups()
    if (src == '1935') == (dst == '1935'):
        return None
    incoming = dst == '1935'
    return (float(stamp), int(src if incoming else dst), 'in' if incoming else 'out',
            {'S': 'SYN' if incoming else 'SYN-ACK', 'F': 'FIN', 'R': 'RST'}[flag])


def observe(db, now, streams, fresh, flags=()):
    """None means unavailable XML. An empty dict is a successful empty sample."""
    with db:
        db.executemany("INSERT INTO flags VALUES (?,?,?,?)", flags)
        db.execute("REPLACE INTO heartbeat VALUES(1,?,?)", (now, streams is not None))
        if streams is None:
            return
        live = {r[0]: r[1:] for r in db.execute(
            "SELECT place,started,seen,received,source FROM sessions WHERE ended IS NULL")}
        for place, (start, seen, received, source) in live.items():
            current = streams.get(place)
            if current:
                age, size, rate = current
                # A changed publisher may replace the old one between polls.
                if size >= received and now - age <= start + 3:
                    db.execute("""UPDATE sessions SET seen=?,received=?,bitrate=?,source='xml'
                                  WHERE place=? AND ended IS NULL""", (now, size, rate, place))
                    continue
                reason = 'unknown' if now - seen > 6 or source == 'hls' else 'replaced'
                end = seen
            elif place in fresh and (fresh[place] > seen + 1 or source == 'hls'):
                db.execute("""UPDATE sessions SET seen=?,source='hls',bitrate=NULL
                              WHERE place=? AND ended IS NULL""", (now, place))
                continue
            elif place in fresh and now - seen < 5:
                # A finishing publisher may flush a final segment. Allow one
                # normal 4 s segment before deciding that only HLS survives.
                db.execute("UPDATE sessions SET source='pending',bitrate=NULL WHERE place=? AND ended IS NULL",
                           (place,))
                continue
            else:
                reason = 'unknown' if now - seen > 6 or source == 'hls' else 'absent'
                end = seen if reason == 'unknown' else min(now, seen + 1)
            db.execute("""UPDATE sessions SET ended=?,reason=? WHERE place=? AND ended IS NULL""",
                       (end, reason, place))
            if current:
                live[place] = None

        for place, (age, size, rate) in streams.items():
            if live.get(place):
                continue
            start = now - age
            last = db.execute("SELECT ended,reason FROM sessions WHERE place=? ORDER BY id DESC LIMIT 1",
                              (place,)).fetchone()
            gap = None
            if last and last[1] != 'unknown' and 0 <= start - last[0] <= RETURN_LIMIT:
                gap = round(start - last[0], 2)
            db.execute("""INSERT INTO sessions(place,started,seen,received,bitrate,gap,source)
                          VALUES(?,?,?,?,?,?,'xml')""", (place, start, now, size, rate, gap))


def report(path, now, hours, place):
    if hours not in WINDOWS or not 0 <= place <= 16:
        raise ValueError
    with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=.4)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        beat = db.execute("SELECT at,xml_ok FROM heartbeat").fetchone()
        if not beat:
            raise sqlite3.DatabaseError
        since = now - hours * 3600
        args = (since, place, place)
        where = " WHERE (ended IS NULL OR ended>=?) AND (?=0 OR place=?)"
        rows = db.execute("SELECT * FROM sessions" + where + " ORDER BY id DESC LIMIT 500", args)
        summary = db.execute("""SELECT count(*) AS total,
            count(CASE WHEN started>=? AND gap IS NOT NULL THEN 1 END) AS returns,
            avg(CASE WHEN started>=? THEN gap END) AS mean_gap FROM sessions""" + where,
            (since, since, *args)).fetchone()
        flags = db.execute("SELECT * FROM flags WHERE at>=? ORDER BY at DESC LIMIT 100", (since,))
        tcp = db.execute("SELECT at,rows_json FROM tcp_snapshot").fetchone()
        sockets = json.loads(tcp['rows_json']) if tcp and 0 <= now-tcp['at'] < 15 else None
        return dict(sockets=sockets, updated=beat['at'], online=0 <= now-beat['at'] < 8 and bool(beat['xml_ok']),
                    summary=dict(summary), sessions=[dict(r) for r in rows], flags=[dict(r) for r in flags])
