'use strict';

const el = id => document.getElementById(id);
for (let i = 1; i <= 16; i++) el('place').add(new Option('place' + i, i));
let data;
let controller;

function stamp(t, precise = false) {
    const zone = el('zone').value;
    const date = new Date(t * 1000);
    const shift = zone === 'UTC' ? 0 : zone === 'MSK' ? 180 : -date.getTimezoneOffset();
    return new Date(date.getTime() + shift * 60000).toISOString().slice(0, precise ? 23 : 19).replace('T', ' ');
}

function duration(seconds) {
    const s = Math.max(0, Math.floor(seconds));
    return [Math.floor(s / 3600), Math.floor(s / 60) % 60, s % 60]
        .map(n => String(n).padStart(2, '0')).join(':');
}

function table(id, rows, columns) {
    const body = el(id);
    body.replaceChildren();
    if (!rows.length) {
        const cell = body.insertRow().insertCell();
        cell.colSpan = columns;
        cell.textContent = data ? 'No events recorded in this period' : 'No data';
    }
    for (const values of rows) {
        const row = body.insertRow();
        for (const value of values) {
            const cell = row.insertCell();
            cell.textContent = value;
            if (value === 'Live') cell.className = 'ok';
            if (['RST', 'Unknown', 'HLS only'].includes(value)) cell.className = 'warn';
        }
    }
}

function render() {
    el('export').disabled = !data?.sessions.length;
    const status = el('health');
    status.className = data?.online ? 'ok' : 'warn';
    status.textContent = data ? (data.online ? 'Online · ' : 'Stale · ') + stamp(data.updated)
        : 'Diagnostics unavailable · check the collector';
    el('total').textContent = data?.summary.total ?? '—';
    el('returns').textContent = data?.summary.returns ?? '—';
    el('gap').textContent = data?.summary.mean_gap == null ? '—' : data.summary.mean_gap.toFixed(1) + ' s';
    table('sessions', (data?.sessions || []).map(s => [
        'place' + s.place, stamp(s.started),
        s.reason === 'unknown' ? 'Unknown' : s.ended != null ? stamp(s.ended)
            : !data.online ? 'Unknown' : s.source === 'hls' ? 'HLS only' : s.source === 'pending' ? 'Checking' : 'Live',
        duration((s.ended ?? s.seen) - s.started),
        s.gap == null ? '—' : s.gap.toFixed(1) + ' s',
        (s.received / 1e6).toFixed(1) + ' MB',
        s.bitrate == null ? '—' : (s.bitrate / 1e6).toFixed(2) + ' Mbps'
    ]), 7);
    table('sockets', (data?.sockets || []).map(s => [
        s.port, s.rtt == null ? '—' : s.rtt + ' ms',
        s.bytes_received == null ? '—' : (s.bytes_received / 1e6).toFixed(1) + ' MB',
        s.data_segs_in ?? '—', s.rcv_ooopack ?? '—'
    ]), 5);
    if (!data?.sockets) el('sockets').rows[0].cells[0].textContent = 'Socket statistics unavailable';
    table('flags', (data?.flags || []).map(f => [
        stamp(f.at, true), f.port, f.direction === 'in' ? 'Peer → receiver' : 'Receiver → peer', f.flag
    ]), 4);
}

async function refresh() {
    controller?.abort();
    const local = controller = new AbortController();
    const timer = setTimeout(() => local.abort(), 4500);
    try {
        const query = new URLSearchParams({place: el('place').value, hours: el('hours').value});
        const r = await fetch('/api/node/diagnostics?' + query, {cache:'no-store', signal:local.signal});
        if (!r.ok) throw new Error();
        const result = await r.json();
        if (controller === local) data = result;
    } catch {
        if (controller === local) data = null;
    } finally {
        clearTimeout(timer);
        if (controller === local) render();
    }
}

el('export').onclick = () => {
    const iso = t => t == null ? '' : new Date(t * 1000).toISOString();
    const rows = ['place,start_utc,end_utc,last_seen_utc,reason,prior_gap_seconds,bytes,last_bps'];
    for (const s of data.sessions) {
        rows.push([s.place, iso(s.started), iso(s.ended), iso(s.seen), s.reason || (data.online ? s.source : 'unknown'),
            s.gap, s.received, s.bitrate].join(','));
    }
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([rows.join('\r\n')], {type:'text/csv'}));
    a.download = 'rtmp-sessions-utc.csv';
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 5000);
};
el('place').onchange = el('hours').onchange = refresh;
el('zone').onchange = render;
refresh();
setInterval(refresh, 5000);
