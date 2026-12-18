"""Private diagnostics only. Never copy RTMP names, URLs or arguments."""
from collections import Counter
import ipaddress
import json
import re


def endpoint(value):
    """RTMP XML usually has just an IP. Some builds include a peer port."""
    try:
        return str(ipaddress.ip_address(value)), None
    except ValueError:
        host, _, port = value.rpartition(':')
        try:
            if port.isdecimal() and 0 < int(port) <= 65535:
                return str(ipaddress.ip_address(host.strip('[]'))), int(port)
        except ValueError:
            pass
    return None, None


def migrate(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS network(
            session_id INTEGER PRIMARY KEY, ip TEXT, port INTEGER,
            rtt_min REAL, rtt_max REAL, rtt_sum REAL DEFAULT 0, n INTEGER DEFAULT 0,
            data_segs_in INTEGER, rcv_ooopack INTEGER, sampled REAL,
            rate_sum REAL DEFAULT 0, rate_count INTEGER DEFAULT 0, rate_max INTEGER,
            closed_at REAL, close_flag TEXT, close_direction TEXT);
        CREATE TABLE IF NOT EXISTS points(
            place INTEGER, at REAL, session_id INTEGER, rate INTEGER,
            rtt REAL, delta INTEGER, PRIMARY KEY(place,at)) WITHOUT ROWID;
        CREATE INDEX IF NOT EXISTS points_expiry ON points(at);
        CREATE TABLE IF NOT EXISTS flag_peers(event INTEGER PRIMARY KEY, ip TEXT);
        CREATE TRIGGER IF NOT EXISTS forget_peer AFTER DELETE ON flags
            BEGIN DELETE FROM flag_peers WHERE event=OLD.rowid; END;
        CREATE TRIGGER IF NOT EXISTS forget_network AFTER DELETE ON sessions
            BEGIN DELETE FROM network WHERE session_id=OLD.id; END;
        CREATE VIEW IF NOT EXISTS tcp_events AS
            SELECT f.at, f.port, f.direction, f.flag, p.ip
            FROM flags f LEFT JOIN flag_peers p ON f.rowid=p.event;
        CREATE INDEX IF NOT EXISTS session_place ON sessions(place,id);
    """)


def parse_flag(line):
    m = re.match(r'^(\d+\.\d+) IP ([\d.]+)\.(\d+) > ([\d.]+)\.(\d+): Flags \[([SFR])', line)
    if not m:
        return None
    stamp, left, src, right, dst, flag = m.groups()
    if (src == '1935') == (dst == '1935'):
        return None
    incoming = dst == '1935'
    ip, _ = endpoint(left if incoming else right)
    if not ip:
        return None
    return (float(stamp), int(src if incoming else dst), 'in' if incoming else 'out',
            {'S': 'SYN' if incoming else 'SYN-ACK', 'F': 'FIN', 'R': 'RST'}[flag], ip)


def append_events(db, events):
    for at, port, direction, flag, ip in events:
        event = db.execute("INSERT INTO flags VALUES(?,?,?,?)", (at, port, direction, flag))
        db.execute("INSERT INTO flag_peers VALUES(?,?)", (event.lastrowid, ip))


def bind_sockets(db, sessions, peers, sockets):
    """Prefer explicit endpoints and existing links. Never zip by order or bitrate."""
    assigned = {}
    counts = Counter(ip for ip, _ in peers.values())
    for place, sid in sessions.items():
        ip, port = peers.get(place, (None, None))
        if not ip:
            continue
        old = db.execute("SELECT ip,port FROM network WHERE session_id=?", (sid,)).fetchone()
        if old and old[0] and old[0] != ip:
            continue
        port = (old and old[1]) or port
        candidates = [s for s in sockets if s['ip'] == ip]
        if not port and (counts[ip] > 1 or len(candidates) > 1):
            # Some RTMP builds only report a peer IP. If one SYN matches
            # one application start and its socket is still open, use it.
            start = db.execute("SELECT started FROM sessions WHERE id=?", (sid,)).fetchone()
            if not start:
                continue
            nearby = db.execute("""SELECT count(*) FROM sessions
                WHERE started BETWEEN ? AND ?""", (start[0]-3,start[0]+3)).fetchone()[0]
            if nearby != 1:
                continue
            ports = db.execute("""SELECT DISTINCT port FROM tcp_events WHERE ip=? AND flag='SYN'
                AND direction='in' AND at BETWEEN ? AND ?""",
                (ip,start[0]-2,start[0]+1)).fetchall()
            if len(ports) != 1:
                continue
            port = ports[0][0]
        matches = [s for s in candidates if not port or s['port'] == port]
        if len(matches) == 1:
            assigned[place] = matches[0]
    used = Counter((s['ip'], s['port']) for s in assigned.values())
    return {p:s for p,s in assigned.items() if used[s['ip'],s['port']] == 1}


def sample(db, now, peers, sockets):
    rows = db.execute("SELECT place,id,bitrate FROM sessions WHERE ended IS NULL AND source='xml'")
    live = {place:(sid,rate) for place,sid,rate in rows}
    linked = bind_sockets(db, {k:v[0] for k,v in live.items()}, peers, sockets or [])
    for place, (sid, rate) in live.items():
        ip, _ = peers.get(place, (None, None))
        sock = linked.get(place, {})
        if sock:
            sock['place'] = place
            sock['bitrate'] = rate
        db.execute("INSERT OR IGNORE INTO network(session_id) VALUES(?)", (sid,))
        prev, stamp = db.execute("SELECT rcv_ooopack,sampled FROM network WHERE session_id=?", (sid,)).fetchone()
        ooo = sock.get('rcv_ooopack')
        delta = None
        if prev is not None and ooo is not None and ooo >= prev and 0 < now - stamp < 9:
            delta = ooo - prev
        rtt = sock.get('rtt')
        db.execute("""UPDATE network SET ip=coalesce(ip,?),port=coalesce(port,?),
            rate_sum=rate_sum+?, rate_count=rate_count+1,rate_max=max(coalesce(rate_max,0),?),
            data_segs_in=coalesce(?,data_segs_in),rcv_ooopack=coalesce(?,rcv_ooopack),
            sampled=CASE WHEN ? IS NULL THEN sampled ELSE ? END WHERE session_id=?""",
            (ip,sock.get('port'),rate,rate,sock.get('data_segs_in'),ooo,ooo,now,sid))
        if rtt is not None:
            db.execute("""UPDATE network SET n=n+1,rtt_sum=rtt_sum+?,
                rtt_min=min(coalesce(rtt_min,?),?),rtt_max=max(coalesce(rtt_max,?),?)
                WHERE session_id=?""", (rtt,rtt,rtt,rtt,rtt,sid))
        db.execute("INSERT OR REPLACE INTO points VALUES(?,?,?,?,?,?)", (place,now,sid,rate,rtt,delta))
    db.execute("REPLACE INTO tcp_snapshot VALUES(1,?,?)", (now, json.dumps(sockets)))


def link_closures(db, now):
    # A FIN may arrive before the first missing XML poll, or in a later FIFO batch.
    rows = db.execute("""SELECT id,started,ended,ip,port FROM sessions JOIN network ON session_id=id
        WHERE ended BETWEEN ? AND ? AND reason!='unknown' AND closed_at IS NULL AND port IS NOT NULL""",
        (now-30, now)).fetchall()
    for sid,start,end,ip,port in rows:
        events = db.execute("""SELECT at,flag,direction FROM tcp_events WHERE ip=? AND port=?
            AND at BETWEEN ? AND ? ORDER BY at""", (ip,port,max(start,end-4),end+2)).fetchall()
        for stamp,flag,direction in events:
            if flag == 'SYN':
                break
            if flag in ('FIN','RST'):
                db.execute("UPDATE network SET closed_at=?,close_flag=?,close_direction=? WHERE session_id=?",
                           (stamp,flag,direction,sid))
                break


def chart(db, now, hours, place):
    if not place:
        latest = db.execute("SELECT place FROM sessions ORDER BY ended IS NULL DESC,id DESC LIMIT 1").fetchone()
        place = latest[0] if latest else 1
    step = {1:5,24:120,168:900}[hours]
    since = now - hours * 3600
    points = db.execute("""SELECT cast(at/? AS INTEGER)*? AS bucket,avg(rate),avg(rtt),sum(delta)
        FROM points WHERE place=? AND at>=? GROUP BY bucket ORDER BY bucket""",
        (step,step,place,since))
    markers = db.execute("""SELECT started FROM sessions WHERE place=? AND started>=?
                            AND gap IS NOT NULL ORDER BY started""", (place,since))
    return dict(place=place,step=step,since=since,until=now,points=[list(p) for p in points],
                markers=[r[0] for r in markers])
