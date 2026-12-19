#!/usr/bin/env bash
# Haftalik DNS kapsam ozeti — Jarvis
set -euo pipefail
REMOTE_DIR="${REMOTE_DIR:-/home/${USER}/pi-gateway}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../lib/env-file.sh
source "$SCRIPT_DIR/../lib/env-file.sh"
read_remote_dotenv || { echo "[dns-weekly] HATA: .env" >&2; exit 1; }
# shellcheck source=../lib/notify.sh
source "$SCRIPT_DIR/../lib/notify.sh"
log() { echo "[dns-weekly] $*"; }

notify_enabled || { log "Jarvis notify kapalı — atlandı"; exit 0; }

state="${ADGUARD_DNS_COVERAGE_STATE_PATH:-/var/lib/pi-gateway/dns-coverage-state.json}"
audit="${REMOTE_DIR}/scripts/pi/audit-dns-coverage.sh"
[[ -x "$audit" ]] && ADGUARD_COVERAGE_AUDIT_MODE=warn REMOTE_DIR="$REMOTE_DIR" bash "$audit" >/dev/null 2>&1 || true

mapfile -t _dns_weekly < <(python3 - "$state" "$SCRIPT_DIR/../lib" <<'PY'
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[2])
from gateway_observations import dns_coverage
st = dns_coverage(Path(sys.argv[1]))
pct = st.get("coverage_percent", -1)
active = st.get("active_devices", -1)
using = st.get("using_pi_dns", -1)
status = st.get("status", "unknown")
if pct >= 0:
    detail = f"Doğrulanan cihaz: {using}/{active} (%{pct}) — durum {status}"
else:
    detail = "Kanıt yok"
if st.get("protocol_unknown"):
    detail += " — protokol API bilinmiyor"
action = "Bypass: /dns veya make audit-dns · TV/IoT: elle Pi DNS · Modem DNS2=.1 tavanı"
print(status)
print(detail)
print(action)
PY
)
status="${_dns_weekly[0]:-unknown}"
detail="${_dns_weekly[1]:-Kanıt yok}"
action="${_dns_weekly[2]:-}"

if [[ "$status" == "ok" && "${NOTIFY_DNS_WEEKLY_OK:-false}" != "true" ]]; then
  log "OK (kapsam tam — sessiz)"
  exit 0
fi
[[ "$status" != "off" ]] || exit 0

body="$(notify_html_alert "$detail" "$action")"
if NOTIFY_STRICT_RETURN=1 notify_message "📋 Haftalık DNS Kapsam" "$body" "dns-weekly-report" "HTML"; then
  log "Kuyruğa alındı"
else
  rc=$?
  [[ "$rc" == 2 ]] || exit "$rc"
  log "Gönderim atlandı"
fi
