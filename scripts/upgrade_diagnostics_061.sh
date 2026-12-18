#!/usr/bin/env bash
# Targeted upgrade from the deployed 0.6.0, using a separate verified checkout.
set -Eeuo pipefail
export LC_ALL=C SYSTEMD_PAGER=cat PYTHONDONTWRITEBYTECODE=1
umask 077
src=$(cd "$(dirname "$0")/.." && pwd)
base=1fa0eba96a122ab8e1d13a5b4563854a10e0c18b
dst=/opt/cricket-rtmp-node
db=/var/lib/cricket-diagnostics/history.sqlite3
store=/var/backups/cricket-rtmp-node
services=(restream-manager cricket-diagnostics cricket-tcp-flags)
changed=(app/collector.py app/diagnostics.py app/restream_manager.py app/version.py
         web/diagnostics.css web/diagnostics.html web/diagnostics.js
         scripts/enable_diagnostics.sh tests/test_diagnostics.py docs/DIAGNOSTICS.md)
added=(app/telemetry.py tests/test_telemetry.py scripts/upgrade_diagnostics_061.sh)
test "$EUID" = 0
test "$src" != "$dst"
test -f "$dst/.cricket-rtmp-node-managed"
test -s "$db"
test "${1:-}" = apply || test "${1:-}" = check
cd "$src"
test "$(git rev-parse HEAD^)" = "$base"
git diff --exit-code HEAD --quiet
install -d -m 0700 "$store"
exec 9>"$store/.update.lock"
flock -n 9
for item in "${changed[@]}"; do
    if ! git show "$base:$item" | cmp -s - "$dst/$item"; then
        echo "Unexpected 0.6.0 file: $item" >&2
        exit 1
    fi
done
for item in "${added[@]}"; do
    test ! -e "$dst/$item" && test ! -L "$dst/$item" || exit 1
done
for unit in nginx "${services[@]}"; do systemctl is-active --quiet "$unit"; done
for path in diagnostics.html api/node/diagnostics admin/api/node/diagnostics; do
    code=$(curl -sS --max-time 8 --resolve rtmp.cricket-stream.icu:443:127.0.0.1 \
           -o /dev/null -w '%{http_code}' "https://rtmp.cricket-stream.icu/$path")
    echo "$path HTTP $code"
    test "$code" = 401
done
"$dst/.venv/bin/python" -m unittest discover -s tests -q
echo "Preflight OK"
if [[ $1 == check ]]; then exit 0; fi
backup=$(mktemp -d "$store/diagnostics-061-XXXXXX")
echo "Backup: $backup"
(cd "$dst"; cp -a --parents "${changed[@]}" "$backup/")
rollback() {
    trap - ERR INT TERM
    set +e
    echo "Restoring 0.6.0 from $backup" >&2
    systemctl stop cricket-tcp-flags cricket-diagnostics restream-manager
    for item in "${changed[@]}"; do cp -a "$backup/$item" "$dst/$item"; done
    for item in "${added[@]}"; do rm -f -- "$dst/$item"; done
    # Additive schema is 0.6.0 compatible. Keep new sessions and clear private socket data.
    runuser -u cricket-rtmp -- /usr/bin/python3 -c 'import sqlite3,sys
with sqlite3.connect(sys.argv[1]) as db:
    db.execute("DELETE FROM tcp_snapshot")' "$db"
    systemctl start "${services[@]}"
    systemctl is-active "${services[@]}"
    exit 1
}
trap rollback ERR INT TERM
systemctl stop cricket-tcp-flags cricket-diagnostics restream-manager
cp -a "$db" "$backup/"
for item in "${changed[@]}" "${added[@]}"; do
    mode=0644
    if [[ $item == scripts/* ]]; then mode=0755; fi
    install -m "$mode" "$src/$item" "$dst/$item"
done
systemctl start "${services[@]}"
ready=0
for i in {1..20}; do
    if /usr/bin/python3 - <<'PY' 2>/dev/null
import json,urllib.request
def get(path):
    with urllib.request.urlopen('http://127.0.0.1:5000/api/node/'+path, timeout=3) as r:
        return json.load(r)
h=get('health')
d=get('diagnostics')
if h['version']!='0.6.1' or h['status']!='ok' or not d['online'] or 'chart' not in d:
    raise SystemExit(1)
print(h['version'], d['summary'], 'samples:',len(d['chart']['points']))
PY
    then ready=1; break; fi
    sleep 1
done
test "$ready" = 1
sleep 5
for unit in "${services[@]}"; do systemctl is-active --quiet "$unit"; done
trap - ERR INT TERM
echo "Upgrade completed. Backup: $backup"
systemctl is-active nginx rtmp-auth cricket-restream-supervisor "${services[@]}"
