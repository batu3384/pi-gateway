#!/usr/bin/env bash
# Root-invoked ZTE H3600P audited telemetry & control wrapper (via pi-gateway-ops).
# Modem credentials live only in /etc/pi-gateway/modem-inventory.env (0600 root:root)
# and are never exposed to OpenBot's sandboxed agent processes.
set -euo pipefail

REMOTE_DIR="${REMOTE_DIR:-/home/${USER}/pi-gateway}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
_PG_ENV_LIB="${SCRIPT_DIR}/../lib/env-file.sh"
# shellcheck source=../lib/env-file.sh
source "${_PG_ENV_LIB:?}"
read_remote_dotenv || { echo "[modem-ctl] HATA: .env okunamadı" >&2; exit 1; }

MODEM_CRED_FILE="${MODEM_CREDENTIAL_FILE:-/etc/pi-gateway/modem-inventory.env}"
MODEM_INVENTORY_PATH="${MODEM_INVENTORY_PATH:-${REMOTE_DIR}/data/modem-inventory.json}"
MODEM_URL="${MODEM_URL:-https://${LAN_GATEWAY:-192.168.1.1}}"
REBOOT_CONFIRM_FILE="/run/pi-gateway-ops/modem-reboot.confirm"

if [[ -r "$MODEM_CRED_FILE" ]]; then
  load_env_file "$MODEM_CRED_FILE" || { echo "[modem-ctl] HATA: modem kimlik dosyası okunamadı" >&2; exit 1; }
fi

export MODEM_URL MODEM_ALLOW_HTTP MODEM_TLS_INSECURE MODEM_TLS_CA_FILE MODEM_HTTP_TIMEOUT_SEC
export MODEM_USERNAME MODEM_PASSWORD PI_STATIC_IP LAN_GATEWAY MODEM_INVENTORY_PATH
export MODEM_INVENTORY_ENABLED ENABLE_NETALERTX LAN_SUBNET_CIDR

ZTE_PY="${SCRIPT_DIR}/../lib/zte-h3600p.py"
INV_PY="${SCRIPT_DIR}/../lib/modem_inventory.py"
NI_PY="${SCRIPT_DIR}/../lib/network_intel.py"

run_sync() {
  python3 -B "$ZTE_PY" --action snapshot --output "$MODEM_INVENTORY_PATH" >/dev/null
  python3 -B "$NI_PY" sync --remote-dir "$REMOTE_DIR" >/dev/null 2>&1 || true
}

cmd="${1:-}"
shift || true

case "$cmd" in
  status)
    run_sync
    python3 -B "$INV_PY" report
    ;;
  clients)
    run_sync
    python3 -B "$INV_PY" clients
    ;;
  ping)
    host="${1:-}"
    [[ -n "$host" ]] || { echo "[modem-ctl] HATA: hedef gerekli" >&2; exit 2; }
    python3 -B "$ZTE_PY" --action ping --host "$host"
    ;;
  dhcp-reserve)
    mac="${1:-}"
    ip="${2:-}"
    name="${3:-}"
    [[ -n "$mac" && -n "$ip" && -n "$name" ]] || { echo "[modem-ctl] HATA: mac ip ad gerekli" >&2; exit 2; }
    python3 -B "$ZTE_PY" --action dhcp-reserve --output "$MODEM_INVENTORY_PATH" --mac "$mac" --ip "$ip" --name "$name"
    python3 -B "$NI_PY" sync --remote-dir "$REMOTE_DIR" >/dev/null 2>&1 || true
    ;;
  dhcp-unreserve)
    mac="${1:-}"
    [[ -n "$mac" ]] || { echo "[modem-ctl] HATA: mac gerekli" >&2; exit 2; }
    python3 -B "$ZTE_PY" --action dhcp-unreserve --output "$MODEM_INVENTORY_PATH" --mac "$mac"
    python3 -B "$NI_PY" sync --remote-dir "$REMOTE_DIR" >/dev/null 2>&1 || true
    ;;
  guest-wifi)
    state="${1:-}"
    [[ "$state" == "on" || "$state" == "off" ]] || { echo "[modem-ctl] HATA: on veya off gerekli" >&2; exit 2; }
    python3 -B "$ZTE_PY" --action guest-wifi --output "$MODEM_INVENTORY_PATH" --state "$state"
    python3 -B "$NI_PY" sync --remote-dir "$REMOTE_DIR" >/dev/null 2>&1 || true
    ;;
  local-dns)
    dns1="${1:-}"
    dns2="${2:-0.0.0.0}"
    [[ -n "$dns1" ]] || { echo "[modem-ctl] HATA: dns1 [dns2] gerekli (or. 94.140.14.14 94.140.15.15)" >&2; exit 2; }
    python3 -B "$ZTE_PY" --action local-dns --output "$MODEM_INVENTORY_PATH" --dns1 "$dns1" --dns2 "$dns2"
    python3 -B "$NI_PY" sync --remote-dir "$REMOTE_DIR" >/dev/null 2>&1 || true
    ;;
  reboot)
    confirm="${1:-}"
    mkdir -p "$(dirname "$REBOOT_CONFIRM_FILE")"
    now="$(date +%s)"
    if [[ "$confirm" != "confirm" ]]; then
      printf '%s\n' "$now" > "$REBOOT_CONFIRM_FILE"
      chmod 600 "$REBOOT_CONFIRM_FILE"
      echo "ONAY GEREKLİ: Modemi yeniden başlatmak interneti ~2 dk keser. 60 sn içinde 'pi-gateway-ops modem reboot confirm' çalıştır."
      exit 0
    fi
    if [[ ! -f "$REBOOT_CONFIRM_FILE" ]]; then
      echo "[modem-ctl] Önce 'pi-gateway-ops modem reboot' ile onay penceresi açılmalı." >&2
      exit 2
    fi
    prev="$(cat "$REBOOT_CONFIRM_FILE" 2>/dev/null || echo 0)"
    rm -f "$REBOOT_CONFIRM_FILE"
    if [[ ! "$prev" =~ ^[0-9]+$ ]] || (( now - prev > 60 )); then
      echo "[modem-ctl] Onay süresi (60 sn) doldu. Yeniden 'pi-gateway-ops modem reboot' çalıştır." >&2
      exit 2
    fi
    python3 -B "$ZTE_PY" --action reboot
    ;;
  *)
    echo "[modem-ctl] Bilinmeyen alt komut: ${cmd:-<boş>}" >&2
    exit 2
    ;;
esac
