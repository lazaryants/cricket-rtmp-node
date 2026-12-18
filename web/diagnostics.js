'use strict';

const el = id => document.getElementById(id);
for (let i = 1; i <= 16; i++) el('place').add(new Option('place' + i, i));
let data;
let controller;

const channel = n => !n ? '—' : (data?.names?.[n] ? data.names[n] + ' · ' : '') + 'place' + n;
const num = (n, divisor = 1) => n == null ? '—' : (n / divisor).toFixed(2);
const direction = d => d === 'in' ? 'Peer → receiver' : 'Receiver → peer';
const peer = s => s.ip ? s.ip + (s.port ? ':' + s.port : '') : '—';
const controls = ['place','hours','zone'];
for (const key of controls) {
    try {
        const val = localStorage.getItem('cricket.' + key);
        if ([...el(key).options].some(o => o.value === val)) el(key).value = val;
    } catch { /* browser storage disabled */ }
}
let pointer = null;
const plots = [...document.querySelectorAll('.plot')];
for (const plot of plots) {
    const canvas = plot.querySelector('canvas');
    canvas.onpointermove = canvas.onpointerdown = e => {
        pointer = Math.max(0, Math.min(1, (e.clientX - canvas.getBoundingClientRect().left) / canvas.clientWidth));
        draw();
    };
    canvas.onpointerleave = () => { pointer = null; draw(); };
}
window.addEventListener('resize', draw);

function draw() {
    const chart = data?.chart;
    el('plots').hidden = !chart?.points.length;
    el('chart-name').textContent = 'Signal history' + (chart ? ' · ' + channel(chart.place) : '');
    if (el('plots').hidden) {
        el('cursor').textContent = '';
        el('chart-note').textContent = 'No samples for this period.';
        return;
    }
    const {points, markers, step, since, until} = chart;
    const span = until - since;
    el('chart-note').textContent = 'Averages and packet increases per ' + step +
        ' s. Red lines mark returns within 60 s. Missing samples leave gaps.';
    const current = pointer == null ? points.at(-1)[0] : Math.floor((since + pointer * span) / step) * step;
    const row = points.find(p => p[0] === current);
    el('cursor').textContent = stamp(current) + ' · ' + el('zone').value;
    const axis = document.querySelector('.axis');
    axis.replaceChildren();
    for (let i=0; i<=4; i++) {
        const tick = document.createElement('span');
        const text = stamp(since + span*i/4);
        tick.textContent = span > 86400 ? text.slice(5,10) : text.slice(11,16);
        axis.append(tick);
    }
    plots.forEach((plot,i) => {
        const canvas = plot.querySelector('canvas');
        const w = canvas.clientWidth, h = canvas.clientHeight;
        const ratio = window.devicePixelRatio || 1;
        canvas.width = w * ratio;
        canvas.height = h * ratio;
        const ctx = canvas.getContext('2d');
        ctx.scale(ratio, ratio);
        const scale = i === 0 ? 1e6 : 1;
        const values = points.map(p => p[i+1]).filter(x => x != null);
        const max = Math.max(1, ...values);
        const x = t => Math.max(0, (t - since) * (w-2) / span);
        const y = v => h - 4 - (h-13) * v / max;
        plot.querySelector('b').textContent = row?.[i+1] == null ? '—' :
            i === 2 ? row[i+1] : num(row[i+1], scale);
        ctx.fillStyle = '#93bde027';
        for (const v of [0,.5,1]) ctx.fillRect(0,y(max*v),w,1);
        ctx.fillStyle = '#a8bed6';
        ctx.font = '11px monospace';
        ctx.fillText(values.length ? num(max,scale) : 'No samples', 3, 10);
        ctx.fillStyle = ctx.strokeStyle = getComputedStyle(plot).color;
        ctx.lineWidth = 1.6;
        let last = null;
        ctx.beginPath();
        for (const point of points) {
            const t = point[0], v = point[i+1];
            if (v == null) { last = null; continue; }
            const px = x(t), py = y(v);
            if (i===2) ctx.fillRect(px,py,Math.max(1,w*step/span*.8),h-py-3);
            else {
                if (last == null || t-last > step*1.5) ctx.moveTo(px,py);
                else ctx.lineTo(px,py);
                ctx.fillRect(px-1,py-1,2,2);
            }
            last = t;
        }
        ctx.stroke();
        ctx.fillStyle = '#ff7479';
        for (const t of markers) ctx.fillRect(x(t),0,1.5,h);
        if (pointer != null) {
            ctx.fillStyle = '#ffffffab';
            ctx.fillRect(pointer*w,0,1,h);
        }
    });
}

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
    for (let i=1;i<=16;i++) el('place').options[i].textContent = channel(i);
    el('tcp-export').disabled = !data?.flags.length;
    draw();
    table('sessions', (data?.sessions || []).map(s => [
        channel(s.place), stamp(s.started),
        s.reason === 'unknown' ? 'Unknown' : s.ended != null ? stamp(s.ended)
            : !data.online ? 'Unknown' : s.source === 'hls' ? 'HLS only' : s.source === 'pending' ? 'Checking' : 'Live',
        duration((s.ended ?? s.seen) - s.started),
        s.gap == null ? '—' : s.gap.toFixed(1) + ' s',
        (s.received / 1e6).toFixed(1) + ' MB', num(s.bitrate,1e6), peer(s),
        s.close_flag ? s.close_flag + ' · ' + direction(s.close_direction) : '—',
        [s.rtt_min,s.rtt_avg,s.rtt_max].map(v=>num(v)).join(' / '),
        [s.rate_avg,s.rate_max].map(v=>num(v,1e6)).join(' / '),
        s.data_segs_in ?? '—', s.rcv_ooopack ?? '—'
    ]), 13);
    table('sockets', (data?.sockets || []).map(s => [
        channel(s.place), s.ip ?? '—', s.port, s.bitrate == null ? '—' : num(s.bitrate,1e6) + ' Mbps',
        s.rtt == null ? '—' : s.rtt + ' ms',
        s.bytes_received == null ? '—' : (s.bytes_received / 1e6).toFixed(1) + ' MB',
        s.data_segs_in ?? '—', s.rcv_ooopack ?? '—'
    ]), 8);
    if (!data?.sockets) el('sockets').rows[0].cells[0].textContent = 'Socket statistics unavailable';
    table('flags', (data?.flags || []).map(f => [
        stamp(f.at, true), f.ip ?? '—', f.port, direction(f.direction), f.flag
    ]), 5);
    function paint(cell, flag, dir) {
        if (flag) cell.classList.add(dir, flag === 'RST' ? 'reset' : flag === 'FIN' ? 'fin' : 'syn');
    }
    data?.flags.forEach((f,i) => {
        const cells = el('flags').rows[i].cells;
        cells[3].classList.add(f.direction);
        paint(cells[4],f.flag,f.direction);
    });
    data?.sessions.forEach((s,i) => paint(el('sessions').rows[i].cells[8],s.close_flag,s.close_direction));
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

const iso = t => t == null ? '' : new Date(t * 1000).toISOString();
function download(name, rows) {
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([rows.join('\r\n')], {type:'text/csv'}));
    a.download = 'rtmp-' + name + '-utc.csv';
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 5000);
}
el('export').onclick = () => {
    const rows = ['place,start_utc,end_utc,last_seen_utc,reason,prior_gap_seconds,bytes,last_bps,peer_ip,port,avg_bps,peak_bps,min_rtt_ms,avg_rtt_ms,max_rtt_ms,data_segments,out_of_order,first_close_utc,flag,direction'];
    for (const s of data.sessions) {
        rows.push([s.place, iso(s.started), iso(s.ended), iso(s.seen), s.reason || (data.online ? s.source : 'unknown'),
            s.gap, s.received, s.bitrate, s.ip, s.port, s.rate_avg, s.rate_max,
            s.rtt_min, s.rtt_avg, s.rtt_max, s.data_segs_in, s.rcv_ooopack,
            iso(s.closed_at),s.close_flag,s.close_direction].join(','));
    }
    download('sessions',rows);
};
el('tcp-export').onclick = () => {
    const rows = ['time_utc,unix_seconds,peer_ip,port,direction,flag'];
    for (const f of data.flags) rows.push([iso(f.at),f.at.toFixed(6),f.ip,f.port,f.direction,f.flag].join(','));
    download('events', rows);
};
for (const key of controls) {
    el(key).onchange = () => {
        try { localStorage.setItem('cricket.' + key,el(key).value); } catch { /* optional */ }
        if (key === 'zone') render();
        else refresh();
    };
}
refresh();
setInterval(refresh, 5000);
