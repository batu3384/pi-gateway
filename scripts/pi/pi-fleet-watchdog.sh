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
TIMING_JSON="/var/lib/pi-gateway/watchdog-timing.json"
TEMP_MAX=75000
WATCHDOG_START_MS="$(date +%s%3N 2>/dev/null || echo $(( $(date +%s) * 1000 )))"
WATCHDOG_ALERTS=0
# Never block 2-min watchdog checks on synchronous OpenBot LLM turn delivery (45s/alert).
export OPENBOT_NOTIFY_ASYNC=1

# shellcheck source=../lib/notify.sh
source "${SCRIPT_DIR}/../lib/notify.sh"

# check <key> <title> <fail-detail or empty>
check() {
  local key="watchdog-$1" title="$2" detail="${3:-}"
  if [[ -n "$detail" ]]; then
    notify_send_with_transition "$key" "fail" "$title" "• ${detail}" || true
    WATCHDOG_ALERTS=$((WATCHDOG_ALERTS + 1))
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
[[ "${ENABLE_DOZZLE:-false}" == "true" ]] && containers+=(docker-socket-proxy)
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
if [[ ! -f "$devin_db" ]]; then
  if systemctl is-active --quiet openbot.service 2>/dev/null; then
    devin_err="sessions.db bulunamadı: ${devin_db}"
  fi
else
  # Lightweight schema + single-row read every 2m; deep PRAGMA quick_check runs daily in pi-fleet-maintenance.timer.
  devin_err="$(python3 - "$devin_db" <<'PY' 2>/dev/null || echo "sessions.db okunamadı"
import sqlite3, sys
try:
    con = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True, timeout=2)
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not tables:
        print("sessions.db şeması boş")
    elif "sessions" not in tables:
        print("sessions.db şeması eksik (sessions tablosu yok)")
    else:
        con.execute("SELECT 1 FROM sessions LIMIT 1").fetchone()
    con.close()
except Exception as exc:
    print(f"sessions.db hatası: {exc}")
PY
)"
fi
check devin-db "Devin oturum veritabanı bozuk" "$devin_err"

# Observe bloated Chromium renderer tabs without auto-killing active agent work.
observer=""
python3 "${SCRIPT_DIR}/../lib/openbot-renderer-guard.py" --db "$OB_DB" || observer="renderer"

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

# Early warning only (never kills or restricts OpenBot) when swap is near cap and host RAM is tight.
mem_press_detail=""
_ob_swap_cur="$(cat /sys/fs/cgroup/system.slice/openbot.service/memory.swap.current 2>/dev/null || echo 0)"
_ob_swap_max="$(cat /sys/fs/cgroup/system.slice/openbot.service/memory.swap.max 2>/dev/null || echo 0)"
_host_avail_kb="$(awk '/^MemAvailable:/{print $2}' /proc/meminfo 2>/dev/null || echo 0)"
[[ "$_ob_swap_cur" =~ ^[0-9]+$ ]] || _ob_swap_cur=0
[[ "$_ob_swap_max" =~ ^[0-9]+$ ]] || _ob_swap_max=0
[[ "$_host_avail_kb" =~ ^[0-9]+$ ]] || _host_avail_kb=0
if (( _ob_swap_max > 0 && _ob_swap_cur * 100 / _ob_swap_max >= 92 && _host_avail_kb < 614400 )); then
  mem_press_detail="OpenBot swap $((_ob_swap_cur / 1048576))/$((_ob_swap_max / 1048576)) MiB, host MemAvailable $((_host_avail_kb / 1024)) MiB"
fi
check memory-pressure "OpenBot bellek/swap baskısı yüksek" "$mem_press_detail"

# Cached (every 6h on verified success) Vaultwarden Tailscale HTTPS certificate expiry check (<14d).
# Fail-closed: DNS/TLS errors report an explicit failure and do NOT advance the cache stamp.
if [[ "${ENABLE_VAULTWARDEN:-false}" == "true" && -n "${VAULTWARDEN_DOMAIN:-}" ]] && command -v openssl >/dev/null 2>&1; then
  _vw_cert_stamp="/run/pi-gateway/vaultwarden-cert-check.ts"
  _now_ts="$(date +%s)"
  _last_ts="$(cat "$_vw_cert_stamp" 2>/dev/null || echo 0)"
  [[ "$_last_ts" =~ ^[0-9]+$ ]] || _last_ts=0
  if (( _now_ts - _last_ts >= 21600 )); then
    _ts_ip="$(tailscale ip -4 2>/dev/null | head -1 || true)"
    _vw_cert_err="$(python3 - "${VAULTWARDEN_DOMAIN}" "${_ts_ip}" <<'PY' 2>/dev/null || echo "Vaultwarden TLS kontrolü çalıştırılamadı"
import datetime, socket, subprocess, sys, urllib.parse
u = urllib.parse.urlparse(sys.argv[1])
host = u.hostname or ""
port = u.port or 443
ts_ip = (sys.argv[2] if len(sys.argv) > 2 else "").strip()
if not host:
    print("VAULTWARDEN_DOMAIN geçersiz")
    sys.exit(0)
connect_host = host
try:
    socket.getaddrinfo(host, port)
except OSError:
    if ts_ip:
        connect_host = ts_ip
    else:
        print(f"Vaultwarden TLS DNS çözümü başarısız ({host})")
        sys.exit(0)
try:
    p = subprocess.run(
        ["openssl", "s_client", "-connect", f"{connect_host}:{port}", "-servername", host],
        input=b"", stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=8, check=False,
    )
    out = p.stdout.decode("utf-8", errors="replace")
    start = out.find("-----BEGIN CERTIFICATE-----")
    end = out.find("-----END CERTIFICATE-----")
    if start < 0 or end < 0:
        print(f"Vaultwarden TLS sertifikası alınamadı ({connect_host}:{port})")
        sys.exit(0)
    pem = out[start : end + len("-----END CERTIFICATE-----")] + "\n"
    x = subprocess.run(
        ["openssl", "x509", "-noout", "-enddate"],
        input=pem.encode("utf-8"), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=5, check=True,
    ).stdout.decode("utf-8").strip()
    raw = x.split("=", 1)[1].strip()
    exp = datetime.datetime.strptime(raw, "%b %d %H:%M:%S %Y %Z").replace(tzinfo=datetime.timezone.utc)
    days = (exp - datetime.datetime.now(datetime.timezone.utc)).days
    if days < 14:
        print(f"Vaultwarden TLS sertifikası {days} gün içinde doluyor ({exp.date().isoformat()})")
except Exception as exc:
    print(f"Vaultwarden TLS doğrulama hatası: {type(exc).__name__}")
PY
)"
    check vaultwarden-cert "Vaultwarden HTTPS sertifikası yenilenmeli" "$_vw_cert_err"
    if [[ -z "$_vw_cert_err" ]]; then
      printf '%s\n' "$_now_ts" >"$_vw_cert_stamp" 2>/dev/null || true
    fi
  fi
fi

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

# Write heartbeat before exporting OpenBot metrics so watchdog_heartbeat_age_seconds reflects this run.
printf '%s\n' "$(date -Is)" >"$HB"
python3 "${SCRIPT_DIR}/../lib/openbot-metrics.py" \
  --db "$OB_DB" \
  --personal-ops-db "${PERSONAL_OPS_DB:-${OPENBOT_DATA_ROOT:-/mnt/ssd/openbot-native}/OpenBot/Shared/Data/personal-ops.db}" \
  --url-file "$(dirname "$OB_DB")/automation/url" \
  --out "${PI_GATEWAY_METRICS_DIR:-/var/lib/pi-gateway/metrics}/pi_gateway_openbot.prom" || observer="${observer:+$observer }metrics"
check telemetry "OpenBot ölçümleri eksik" "$observer"
_wd_end_ms="$(date +%s%3N 2>/dev/null || echo $(( $(date +%s) * 1000 )))"
_wd_dur_ms=$(( _wd_end_ms - WATCHDOG_START_MS ))
(( _wd_dur_ms < 0 )) && _wd_dur_ms=0
printf '{"ts":"%s","duration_ms":%d,"alerts_triggered":%d}\n' "$(date -Is)" "$_wd_dur_ms" "$WATCHDOG_ALERTS" >"${TIMING_JSON}.tmp" 2>/dev/null \
  && mv -f "${TIMING_JSON}.tmp" "$TIMING_JSON" 2>/dev/null || rm -f "${TIMING_JSON}.tmp" 2>/dev/null || true
if (( WATCHDOG_ALERTS > 0 )) && [[ -f "${SCRIPT_DIR}/../lib/notify-outbox.py" ]]; then
  timeout 15 python3 "${SCRIPT_DIR}/../lib/notify-outbox.py" flush >/dev/null 2>&1 || true
fi
[[ -z "$observer" ]] || exit 1
exit 0
