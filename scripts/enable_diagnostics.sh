#!/usr/bin/env bash
# Install optional services only after the managed node update has succeeded.
set -Eeuo pipefail
export SYSTEMD_PAGER=cat
cd /opt/cricket-rtmp-node
test -f .cricket-rtmp-node-managed
test "$(id -u)" = 0
test -x /usr/bin/tcpdump
test -d /sys/class/net/ens3
test -x /usr/bin/ss
test -f app/collector.py
systemctl is-active --quiet nginx
systemctl is-active --quiet restream-manager
curl -fsS --max-time 5 http://127.0.0.1:5000/api/node/health |
    .venv/bin/python -c 'import json,sys
report=json.load(sys.stdin)
print(report)
sys.exit(0 if report["status"]=="ok" and report["version"]=="0.6.1" else 1)'

units=(cricket-diagnostics.service cricket-tcp-flags.service)
systemd-analyze verify systemd/optional/cricket-{diagnostics,tcp-flags}.service
for unit in "${units[@]}"; do
    dest=/etc/systemd/system/$unit
    if [[ -e "$dest" ]] && ! cmp -s "systemd/optional/$unit" "$dest"; then
        echo "Existing unit differs: $unit" >&2
        exit 1
    fi
done
for unit in "${units[@]}"; do
    install -m 0644 "systemd/optional/$unit" "/etc/systemd/system/$unit"
done
systemctl daemon-reload
systemctl start cricket-diagnostics.service
for i in {1..15}; do
    if [[ -p /run/cricket-diagnostics/flags ]] &&
        curl -fs --max-time 3 http://127.0.0.1:5000/api/node/diagnostics |
        .venv/bin/python -c 'import json,sys
d=json.load(sys.stdin)
print("online", d["online"], "sessions", d["summary"]["total"])
sys.exit(0 if d["online"] else 1)' 2>/dev/null
    then
        systemctl enable cricket-diagnostics.service
        systemctl start cricket-tcp-flags.service
        sleep 3
        systemctl is-active --quiet cricket-tcp-flags.service
        systemctl enable cricket-tcp-flags.service
        systemctl is-active nginx restream-manager "${units[@]}"
        exit 0
    fi
    sleep 1
done
echo "Check journalctl -u cricket-diagnostics.service -n 25" >&2
exit 1
