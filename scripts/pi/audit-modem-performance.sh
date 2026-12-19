#!/usr/bin/env bash
# ZTE H3600P: son modem envanteri ve DHCP teklifi.
set -euo pipefail
REMOTE_DIR="${REMOTE_DIR:-/home/${USER}/pi-gateway}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../lib/env-file.sh
source "$SCRIPT_DIR/../lib/env-file.sh"
read_remote_dotenv || { echo "[modem-audit] HATA: .env" >&2; exit 1; }

log() { echo "[modem-audit] $*"; }
fail=0
note_fail() { log "FAIL $1"; fail=1; }

PI_IP="${PI_STATIC_IP:-}"

if [[ "${1:-}" == "--self-check" ]]; then
  python3 -B "$SCRIPT_DIR/../lib/modem_inventory.py" --self-check
  log "self-check OK"
  exit 0
fi

if [[ "${MODEM_INVENTORY_ENABLED:-false}" != "true" ]]; then
  log "MODEM_INVENTORY_ENABLED=false — sadece dhcp sniff"
else
  # Only the inventory service owns the modem session.
  REMOTE_DIR="$REMOTE_DIR" python3 -B - "$SCRIPT_DIR/../lib" "$PI_IP" <<'PY' || note_fail "lan-dhcp-audit"
import sys

sys.path.insert(0, sys.argv[1])
from modem_inventory import load_modem_inventory, modem_report

inventory = load_modem_inventory()
print(modem_report(inventory, sys.argv[2]))
if not inventory["fresh"] or not inventory["lan_dhcp"]:
    sys.exit(1)
PY
fi

echo "=== DHCP sniff ==="
# shellcheck source=../lib/dhcp-dns-offer.sh
source "$SCRIPT_DIR/../lib/dhcp-dns-offer.sh"
GATEWAY_IP="${GATEWAY_IP:-${MODEM_GATEWAY:-192.168.1.1}}"
dhcp_rc=0
check_dhcp_dns_offer "${PI_IP:-127.0.0.1}" "$GATEWAY_IP" "${PI_INTERFACE:-eth0}" || dhcp_rc=$?
if [[ "$dhcp_rc" -eq 0 ]]; then
  log "DHCP DNS OK"
elif [[ "$dhcp_rc" -eq 3 ]]; then
  log "WARN: DHCP Pi+modem fallback (ZTE DNS2 beklenen)"
else
  note_fail "dhcp-sniff"
fi

echo "=== Pi DNS ==="
[[ -n "$PI_IP" ]] && grep -q '.' < <(dig +time=2 +tries=1 @"$PI_IP" google.com A +short | head -1) \
  || note_fail "pi-dns"

[[ "$fail" -eq 0 ]] && log "Tamam" && exit 0
log "Sonuc: FAIL"
exit 1
