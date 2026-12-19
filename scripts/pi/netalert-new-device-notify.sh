#!/usr/bin/env bash
# NetAlertX owns hardware MAC events; the inventory timer supplements privacy MACs.
set -euo pipefail
REMOTE_DIR="${REMOTE_DIR:-/home/${USER}/pi-gateway}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
_PG_ENV_LIB="${SCRIPT_DIR}/../lib/env-file.sh"
# shellcheck source=../lib/env-file.sh
source "${_PG_ENV_LIB:?}"
read_remote_dotenv || exit 1
# shellcheck source=../lib/notify.sh
source "${SCRIPT_DIR}/../lib/notify.sh"

notify_enabled || exit 0

send_inventory_alerts() {
  py="${SCRIPT_DIR}/../lib/network_intel.py"
  db="$(dirname "${PI_GATEWAY_STATE_JSON:-/var/lib/pi-gateway/state.json}")/network-intel.db"
  [[ -f "$db" ]] || return 0
  payload="$(python3 "$py" pending --db "$db")"
  [[ -n "$payload" ]] || return 0
  plain="$(python3 -c 'import json,sys; print(json.load(sys.stdin)["plain"])' <<<"$payload")"
  if NOTIFY_STRICT_RETURN=1 notify_message "Ağ Zekâsı: Etiketsiz Cihaz" "$(notify_escape_html "$plain")" "network-intel-new" "HTML"; then
    python3 "$py" ack --db "$db" <<<"$payload"
  else
    rc=$?
    [[ "$rc" == 2 ]] || return "$rc"
  fi
}

if [[ "${LAN_WATCH_ENABLED:-true}" == "true" ]]; then
  send_inventory_alerts
fi

[[ "${ENABLE_NETALERTX:-false}" == "true" ]] || exit 0
db="${NETALERTX_DB:-$REMOTE_DIR/data/netalertx/db/app.db}"
[[ -f "$db" ]] || exit 0
state="${NETALERT_NEW_DEVICE_STATE:-/var/lib/pi-gateway/netalert-new-device.state}"
mkdir -p "$(dirname "$state")"
py="${SCRIPT_DIR}/../lib/netalert-devices.py"

if [[ ! -f "$state" ]]; then
  python3 "$py" --db "$db" --state "$state" --bootstrap >/dev/null
  exit 0
fi

payload="$(python3 "$py" --db "$db" --state "$state" --stream new_device --emit envelope)"
count="$(PAYLOAD="$payload" python3 -c 'import json,os; print(json.loads(os.environ["PAYLOAD"]).get("count") or 0)')"
rowid="$(PAYLOAD="$payload" python3 -c 'import json,os; print(json.loads(os.environ["PAYLOAD"]).get("max_rowid") or 0)')"
if [[ "$count" == "0" ]]; then
  if (( rowid > 0 )); then
    python3 "$py" --db "$db" --state "$state" --commit-rowid "$rowid" >/dev/null
  fi
  exit 0
fi
plain="$(PAYLOAD="$payload" python3 -c 'import json,os; print(json.loads(os.environ["PAYLOAD"]).get("plain") or "")')"
text="$(notify_escape_html "$plain")"
if NOTIFY_STRICT_RETURN=1 notify_message "🆕 Ağda Yeni Cihaz" "$text" "netalert-new-device" "HTML"; then
  python3 "$py" --db "$db" --state "$state" --commit-rowid "$rowid" >/dev/null
else
  rc=$?
  [[ "$rc" == 2 ]] || exit "$rc"
fi
