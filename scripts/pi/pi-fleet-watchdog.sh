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
  OB_DB="$(openbot_db_path)"
else
  OB_DB="/mnt/ssd/openbot-native/config/OpenBot/openbot.db"
fi
HB="/var/lib/pi-gateway/watchdog-heartbeat.txt"
TEMP_MAX=75000

# shellcheck source=../lib/notify.sh
source "${SCRIPT_DIR}/../lib/notify.sh"

# check <key> <title> <fail-detail or empty>
check() {
  local key="watchdog-$1" title="$2" detail="${3:-}"
  if [[ -n "$detail" ]]; then
    notify_send_with_transition "$key" "fail" "$title" "• ${detail}" || true
    printf '%s fail %s\n' "$(date -Is)" "$key"
  else
    notify_send_with_transition "$key" "ok" "${title} — düzeldi" "" || true
  fi
}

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
containers=()
[[ "${ENABLE_DOZZLE:-true}" == "true" ]] && containers+=(docker-socket-proxy)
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

devin_db="/home/${PI_USER:-batu}/.local/share/devin/cli/sessions.db"
devin_err=""
if [[ -f "$devin_db" ]]; then
  devin_err="$(python3 - "$devin_db" <<'PY' 2>/dev/null || echo "sessions.db okunamadı"
import sqlite3, sys
try:
    con = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True, timeout=3)
    res = con.execute("PRAGMA quick_check(1)").fetchone()
    con.close()
    if not res or res[0] != "ok":
        print(f"sessions.db bozuk: {res[0] if res else 'boş'}")
except Exception as exc:
    print(f"sessions.db hatası: {exc}")
PY
)"
fi
check devin-db "Devin oturum veritabanı bozuk" "$devin_err"

# Observe bloated Chromium renderer tabs without auto-killing active agent work;
# export OpenBot/zram/PSS/turns metrics for VictoriaMetrics + Grafana.
observer=""
python3 "${SCRIPT_DIR}/../lib/openbot-renderer-guard.py" --db "$OB_DB" || observer="renderer"
python3 "${SCRIPT_DIR}/../lib/openbot-metrics.py" \
  --db "$OB_DB" \
  --url-file "$(dirname "$OB_DB")/automation/url" \
  --out "/var/lib/pi-gateway/metrics/pi_gateway_openbot.prom" || observer="${observer} metrics"
check telemetry "OpenBot ölçümleri eksik" "$observer"

oom_recent="$(journalctl -k --since '10 minutes ago' --no-pager 2>/dev/null | grep -ciE 'out of memory|oom-killer|killed process' || true)"
check oom "Bellek yetersizliği (OOM)" "$( [[ "${oom_recent:-0}" -gt 0 ]] && echo "Son 10 dakikada ${oom_recent} OOM olayı")"

tmpfs_detail=""
tmp_pct="$(df -P /tmp 2>/dev/null | awk 'NR==2{gsub(/%/,"",$5); print $5}')"
[[ "$tmp_pct" =~ ^[0-9]+$ ]] || tmp_pct=0
if (( tmp_pct >= 75 )); then
  tmpfs_detail="/tmp tmpfs %${tmp_pct} dolu"
fi
agents_shmem="$(awk '/^shmem /{print $2}' /sys/fs/cgroup/system.slice/openbot.service/agents/memory.stat 2>/dev/null || echo 0)"
[[ "$agents_shmem" =~ ^[0-9]+$ ]] || agents_shmem=0
if (( agents_shmem >= 536870912 )); then
  shmem_mib=$(( agents_shmem / 1048576 ))
  tmpfs_detail="${tmpfs_detail:+${tmpfs_detail}; }openbot agents shmem ${shmem_mib} MiB"
fi
check tmpfs "OpenBot /tmp (RAM) şişmesi" "$tmpfs_detail"

# Keep a failed schedule visible until a later scheduled success, not just for 20 minutes.
failed_routines=""
if [[ -f "$OB_DB" ]] && failed_routines="$(python3 - "$OB_DB" <<'PY' 2>/dev/null
import sqlite3, sys
con = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
rows = con.execute("""
    select distinct ar.name, case
      when datetime(t.next_run_at)<datetime('now','-10 minutes') then 'overdue'
      when rr.error like '%service_manager_unavailable%' then 'gateway unavailable'
      when rr.status='cancelled' then 'missed schedule'
      else rr.status end
    from projection_agent_routines ar
    left join projection_routine_triggers t using(routine_id)
    left join projection_routine_runs rr on rr.run_id=(
      select r.run_id from projection_routine_runs r
      where r.routine_id=ar.routine_id and r.run_kind='scheduled'
        and r.status in ('succeeded','failed','interrupted','cancelled')
      order by r.created_at desc limit 1)
    where ar.active=1 and ar.name <> 'Heimdall olayları' and (
      datetime(t.next_run_at)<datetime('now','-10 minutes')
      or rr.status in ('failed','interrupted') or (rr.status='cancelled' and rr.missed_count>0))
    limit 5
""").fetchall()
con.close()
print("; ".join(f"{n}: {e}" if e else n for n, e in rows))
PY
)"
then
  check routines "OpenBot rutini başarısız" "$failed_routines"
  check routines-observer "OpenBot rutin durumu bilinmiyor"
else
  check routines-observer "OpenBot rutin durumu bilinmiyor" "Rutin veritabanı okunamadı"
  exit 1
fi

[[ -z "$observer" ]] || exit 1
printf '%s\n' "$(date -Is)" >"$HB"
exit 0
