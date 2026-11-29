#!/usr/bin/env bash
# Zero-token fleet watchdog: host limits, containers, OpenBot and its routines.
# Each problem is a notify.sh state transition (one alert when it starts, one when it
# clears, repeats rate-limited); DNS, failed gateway units and disk are left to the
# health check so nothing is reported twice.
set -euo pipefail
REMOTE_DIR="${REMOTE_DIR:-/home/${USER:-pi}/pi-gateway}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [[ -f "${SCRIPT_DIR}/../lib/env-file.sh" ]]; then
  # shellcheck source=../lib/env-file.sh
  source "${SCRIPT_DIR}/../lib/env-file.sh"
  read_remote_dotenv || true
fi
if [[ -f "${SCRIPT_DIR}/../lib/openbot-paths.sh" ]]; then
  # shellcheck source=../lib/openbot-paths.sh
  source "${SCRIPT_DIR}/../lib/openbot-paths.sh"
  FLEET="${OPENBOT_FLEET_ROOT:-$(openbot_data_root)/fleet}"
  OB_DB="$(openbot_db_path)"
else
  FLEET="${OPENBOT_FLEET_ROOT:-/mnt/ssd/openbot-native/fleet}"
  OB_DB="/mnt/ssd/openbot-native/config/OpenBot/openbot.db"
fi
HB="${FLEET}/jarvis/watchdog-heartbeat.txt"
STATE="${FLEET}/jarvis/.watchdog-state"
LOG="${FLEET}/jarvis/watchdog.log"
ROTATE_STAMP="${FLEET}/jarvis/.last-shared-rotate"
RAM_MIN_KB=$((350 * 1024))
TEMP_MAX=75000

mkdir -p "${FLEET}/jarvis"
if [[ -f "$LOG" ]] && [[ "$(wc -l <"$LOG" 2>/dev/null || echo 0)" -gt 500 ]]; then
  tail -n 300 "$LOG" >"${LOG}.tmp" && mv -f "${LOG}.tmp" "$LOG"
fi

# Günde bir kez shared/*.md rolling arşivleme (sıfır LLM, non-fatal)
now_epoch="$(date +%s)"
last_rot="$(cat "$ROTATE_STAMP" 2>/dev/null || echo 0)"
if [[ ! "$last_rot" =~ ^[0-9]+$ ]] || (( now_epoch - last_rot >= 86400 )); then
  rot_bin="${SCRIPT_DIR}/fleet-shared-rotate.sh"
  [[ -x "$rot_bin" ]] || rot_bin="${REMOTE_DIR}/scripts/pi/fleet-shared-rotate.sh"
  if [[ -x "$rot_bin" ]]; then
    OPENBOT_FLEET_ROOT="$FLEET" bash "$rot_bin" >>"$LOG" 2>&1 || true
    printf '%s\n' "$now_epoch" >"$ROTATE_STAMP" 2>/dev/null || true
  fi
fi

# shellcheck source=../lib/notify.sh
source "${SCRIPT_DIR}/../lib/notify.sh"

# check <key> <title> <fail-detail or empty>
check() {
  local key="watchdog-$1" title="$2" detail="${3:-}"
  if [[ -n "$detail" ]]; then
    notify_send_with_transition "$key" "fail" "$title" "• ${detail}" || true
    printf '%s fail %s %s\n' "$(date -Is)" "$key" "$detail" >>"$LOG"
  else
    notify_send_with_transition "$key" "ok" "${title} — düzeldi" "" || true
  fi
}

mem_kb="$(awk '/^MemAvailable:/ {print $2}' /proc/meminfo 2>/dev/null || echo 0)"
[[ "$mem_kb" =~ ^[0-9]+$ ]] || mem_kb=0
check ram "Bellek az" "$( (( mem_kb < RAM_MIN_KB )) && echo "Kullanılabilir RAM $((mem_kb / 1024)) MB (< 350 MB)")"

temp="$(cat /sys/class/thermal/thermal_zone0/temp 2>/dev/null || echo 0)"
[[ "$temp" =~ ^[0-9]+$ ]] || temp=0
check temp "CPU sıcaklığı yüksek" "$( (( temp >= TEMP_MAX )) && echo "CPU $((temp / 1000)) °C (≥ 75 °C)")"

thr_detail=""
if command -v vcgencmd >/dev/null 2>&1; then
  thr_hex="$(vcgencmd get_throttled 2>/dev/null | cut -d= -f2 || echo '0x0')"
  if [[ "$thr_hex" =~ ^0x[0-9a-fA-F]+$ ]] && (( (thr_hex & 0x7) != 0 )); then
    thr_detail="Voltaj/ısı kısıtlaması aktif (${thr_hex})"
  fi
fi
check throttle "Pi kısıtlamaya girdi" "$thr_detail"

# Containers the health check does not cover (it owns unbound/adguard/caddy).
containers=(glance gateway-state)
[[ "${ENABLE_GATUS:-true}" == "true" ]] && containers+=(gatus)
[[ "${ENABLE_DOZZLE:-true}" == "true" ]] && containers+=(dozzle docker-socket-proxy)
[[ "${ENABLE_MONITORING:-true}" == "true" ]] && containers+=(victoriametrics grafana node-exporter)
[[ "${ENABLE_NETALERTX:-true}" == "true" ]] && containers+=(netalertx)
[[ "${ENABLE_CROWDSEC:-true}" == "true" ]] && containers+=(crowdsec)
# Degraded storage stops these on purpose; the SSD alert already explains it.
if [[ ! -f /run/pi-gateway/storage-degraded ]]; then
  for c in "${containers[@]}"; do
    st="$(docker inspect -f '{{.State.Status}}|{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$c" 2>/dev/null || echo 'missing|none')"
    d=""
    if [[ "${st%%|*}" != "running" ]]; then d="${c}: ${st%%|*}"
    elif [[ "${st##*|}" == "unhealthy" ]]; then d="${c}: unhealthy"; fi
    check "container-${c}" "Konteyner sorunu: ${c}" "$d"
  done
fi

check openbot "OpenBot servisi durdu" "$(systemctl is-active --quiet openbot.service 2>/dev/null || echo "openbot.service aktif değil")"

oom_recent="$(journalctl -k --since '10 minutes ago' --no-pager 2>/dev/null | grep -ciE 'out of memory|oom-killer|killed process' || true)"
check oom "Bellek yetersizliği (OOM)" "$( [[ "${oom_recent:-0}" -gt 0 ]] && echo "Son 10 dakikada ${oom_recent} OOM olayı")"

# Failed OpenBot routines in the last 20 minutes (silent routine failures).
failed_routines=""
if [[ -f "$OB_DB" ]] && command -v python3 >/dev/null 2>&1; then
  failed_routines="$(python3 - "$OB_DB" <<'PY' 2>/dev/null || true
import sqlite3, sys
con = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
rows = con.execute("""
    select distinct ar.name, substr(coalesce(rr.error, ''), 1, 80)
    from projection_routine_runs rr
    join projection_agent_routines ar on ar.routine_id = rr.routine_id
    where rr.status='failed'
      and datetime(rr.created_at) >= datetime('now', '-20 minutes')
    limit 5
""").fetchall()
con.close()
print("; ".join(f"{n}: {e}" if e else n for n, e in rows))
PY
)"
fi
check routines "OpenBot rutini başarısız" "$failed_routines"

printf '%s\n' "$(date -Is)" >"$HB"
rm -f "$STATE" 2>/dev/null || true
exit 0
