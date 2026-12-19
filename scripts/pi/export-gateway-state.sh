#!/usr/bin/env bash
# Prometheus textfile + JSON gateway state (health timer / make status)
set -euo pipefail
REMOTE_DIR="${REMOTE_DIR:-/home/${USER}/pi-gateway}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../lib/env-file.sh
source "$SCRIPT_DIR/../lib/env-file.sh"
read_remote_dotenv || { echo "[export-state] HATA: .env dotenv parser hatasi" >&2; exit 1; }
METRICS_DIR="${PI_GATEWAY_METRICS_DIR:-/var/lib/pi-gateway/metrics}"
METRICS_FILE="${METRICS_DIR}/pi_gateway.prom"
STATE_JSON="${PI_GATEWAY_STATE_JSON:-/var/lib/pi-gateway/state.json}"
PUBLIC_STATE_JSON="${PI_GATEWAY_PUBLIC_STATE_JSON:-$(dirname "$STATE_JSON")/public/state.json}"
OFFSITE_MARKER="${OFFSITE_MARKER:-/var/lib/pi-gateway/last-offsite-backup}"
DRILL_MARKER="${DRILL_MARKER:-/var/lib/pi-gateway/last-backup-restore-drill}"
DRILL_FAILURE_MARKER="${DRILL_FAILURE_MARKER:-/var/lib/pi-gateway/last-backup-restore-drill-failure}"
OFFSITE_COPY_MARKER="${OFFSITE_COPY_MARKER:-/var/lib/pi-gateway/last-restic-offsite-copy}"
COVERAGE_STATE_PATH="${ADGUARD_DNS_COVERAGE_STATE_PATH:-/var/lib/pi-gateway/dns-coverage-state.json}"
STATE_OWNER="${PI_USER:-${SUDO_USER:-${USER:-pi}}}"
# shellcheck source=../lib/stack-health.sh
source "$SCRIPT_DIR/../lib/stack-health.sh"

run_as_needed() {
  if [[ "${EUID}" -eq 0 ]]; then
    "$@"
  else
    sudo "$@"
  fi
}

usage_pct() {
  local mount="$1"
  if [[ "$mount" != "/" ]] && ! mountpoint -q "$mount" 2>/dev/null; then
    echo ""
    return 0
  fi
  df -P "$mount" 2>/dev/null | awk 'NR==2 {gsub(/%/,""); print $5}' || echo ""
}

file_age_days() {
  local path="$1" mtime
  [[ -f "$path" ]] || { echo -1; return 0; }
  mtime="$(stat -c %Y "$path" 2>/dev/null)" || { echo -1; return 0; }
  echo $(( (${EPOCHSECONDS:-$(date +%s)} - mtime) / 86400 ))
}

degraded=0
storage_degraded && degraded=1
ssd_ok=0
if declare -F ssd_mount_healthy >/dev/null 2>&1; then
  ssd_mount_healthy && ssd_ok=1
elif mountpoint -q /mnt/ssd 2>/dev/null; then
  ssd_ok=1
fi
ssd_fs_errors=0
_ssd_dev_base="$(findmnt -n -o SOURCE /mnt/ssd 2>/dev/null | head -n1 | sed 's|^/dev/||' || true)"
if [[ -n "$_ssd_dev_base" && -r "/sys/fs/ext4/${_ssd_dev_base}/errors_count" ]]; then
  _raw_fs_err="$(tr -d '[:space:]' <"/sys/fs/ext4/${_ssd_dev_base}/errors_count" 2>/dev/null || echo 0)"
  [[ "$_raw_fs_err" =~ ^[0-9]+$ ]] && ssd_fs_errors="$_raw_fs_err"
fi
unset _ssd_dev_base _raw_fs_err
docker_ssd=0
if [[ "${ENABLE_DOCKER_SSD:-false}" == "true" ]] && docker_ssd_root_ok; then
  docker_ssd=1
fi
containerd_ssd=0
_croot="$(grep -E '^root\s*=' /etc/containerd/config.toml 2>/dev/null | head -1 | sed -n 's/.*"\([^"]*\)".*/\1/p' || true)"
if [[ "${CONTAINERD_ON_SSD:-false}" == "true" ]] \
  && [[ "${_croot}" == "${CONTAINERD_SSD_ROOT:-/mnt/ssd/containerd}" ]]; then
  containerd_ssd=1
fi
unset _croot
root_pct="$(usage_pct /)"
ssd_pct="$(usage_pct /mnt/ssd)"
offsite_age="$(file_age_days "$OFFSITE_MARKER")"
drill_age="$(file_age_days "$DRILL_MARKER")"
drill_failed=0
if [[ -f "$DRILL_FAILURE_MARKER" ]] \
  && { [[ ! -f "$DRILL_MARKER" ]] || [[ "$DRILL_FAILURE_MARKER" -nt "$DRILL_MARKER" ]]; }; then
  drill_failed=1
fi
offsite_copy_age="$(file_age_days "$OFFSITE_COPY_MARKER")"
ts="$(date -Iseconds)"

tmp="$(mktemp)"
cat >"$tmp" <<EOF
# HELP pi_gateway_storage_degraded 1 when core-dns degraded mode is active
# TYPE pi_gateway_storage_degraded gauge
pi_gateway_storage_degraded ${degraded}
# HELP pi_gateway_ssd_mount_healthy 1 when SSD mount passes write probe
# TYPE pi_gateway_ssd_mount_healthy gauge
pi_gateway_ssd_mount_healthy ${ssd_ok}
# HELP pi_gateway_ssd_ext4_errors Superblock ext4 error count on SSD mount
# TYPE pi_gateway_ssd_ext4_errors gauge
pi_gateway_ssd_ext4_errors ${ssd_fs_errors}
# HELP pi_gateway_docker_root_on_ssd 1 when Docker data-root matches DOCKER_SSD_ROOT
# TYPE pi_gateway_docker_root_on_ssd gauge
pi_gateway_docker_root_on_ssd ${docker_ssd}
# HELP pi_gateway_containerd_on_ssd 1 when containerd root is on SSD (experimental)
# TYPE pi_gateway_containerd_on_ssd gauge
pi_gateway_containerd_on_ssd ${containerd_ssd}
# HELP pi_gateway_root_usage_percent SD root filesystem usage percent
# TYPE pi_gateway_root_usage_percent gauge
pi_gateway_root_usage_percent ${root_pct:-0}
# HELP pi_gateway_ssd_usage_percent SSD mount usage percent (-1 if unmounted)
# TYPE pi_gateway_ssd_usage_percent gauge
pi_gateway_ssd_usage_percent ${ssd_pct:--1}
# HELP pi_gateway_offsite_backup_age_days Age of the latest snapshot copied to the Mac (-1 missing)
# TYPE pi_gateway_offsite_backup_age_days gauge
pi_gateway_offsite_backup_age_days ${offsite_age}
# HELP pi_gateway_backup_restore_drill_age_days Days since last restore drill (-1 missing)
# TYPE pi_gateway_backup_restore_drill_age_days gauge
pi_gateway_backup_restore_drill_age_days ${drill_age}
# HELP pi_gateway_backup_restore_drill_failed 1 when latest restore drill failed
# TYPE pi_gateway_backup_restore_drill_failed gauge
pi_gateway_backup_restore_drill_failed ${drill_failed}
# HELP pi_gateway_restic_offsite_copy_age_days Days since last B2/R2 copy (-1 missing/disabled)
# TYPE pi_gateway_restic_offsite_copy_age_days gauge
pi_gateway_restic_offsite_copy_age_days ${offsite_copy_age}
EOF

_owner_of() {
  stat -c '%U' "$1" 2>/dev/null || stat -f '%Su' "$1" 2>/dev/null || true
}

_ensure_state_dir() {
  local dir="$1" mode="$2"
  [[ -d "$dir" ]] || run_as_needed mkdir -p "$dir" 2>/dev/null || true
  if [[ -d "$dir" ]] && { [[ "$(_owner_of "$dir")" != "$STATE_OWNER" ]] || [[ ! -w "$dir" ]]; }; then
    run_as_needed chown "${STATE_OWNER}:${STATE_OWNER}" "$dir" 2>/dev/null || true
    [[ -n "$mode" ]] && run_as_needed chmod "$mode" "$dir" 2>/dev/null || true
  fi
}

state_dir="$(dirname "$STATE_JSON")"
_ensure_state_dir "$METRICS_DIR" 775
_ensure_state_dir "$state_dir" ""
_net_intel_py="${SCRIPT_DIR}/../lib/network_intel.py"
[[ -f "$_net_intel_py" ]] || _net_intel_py="${REMOTE_DIR}/scripts/lib/network_intel.py"
if [[ "${LAN_WATCH_ENABLED:-true}" == "true" && -f "$_net_intel_py" ]]; then
  REMOTE_DIR="$REMOTE_DIR" LAN_GATEWAY="${LAN_GATEWAY:-192.168.1.1}" \
    PI_STATIC_IP="${PI_STATIC_IP:-}" LAN_SUBNET_CIDR="${LAN_SUBNET_CIDR:-}" \
    python3 "$_net_intel_py" sync --db "$state_dir/network-intel.db" \
      --summary "$state_dir/network-intel-summary.json" --prom "$METRICS_DIR/pi_gateway_net_intel.prom" \
      || echo "[export-state] WARN network inventory failed" >&2
fi

PROBES_PY="${SCRIPT_DIR}/../lib/gateway-probes.py"
[[ -f "$PROBES_PY" ]] || PROBES_PY="${REMOTE_DIR}/scripts/lib/gateway-probes.py"
probe_json="{}"
if [[ -f "$PROBES_PY" ]]; then
  probe_out="$(REMOTE_DIR="$REMOTE_DIR" python3 "$PROBES_PY" 2>/dev/null || true)"
  if [[ -n "$probe_out" ]]; then
    probe_prom="$(printf '%s\n' "$probe_out" | sed '/^{/,$d')"
    probe_json="$(printf '%s\n' "$probe_out" | sed -n '/^{/,$p')"
    [[ -n "$probe_prom" ]] && printf '%s\n' "$probe_prom" >>"$tmp"
  fi
fi
python3 - "$COVERAGE_STATE_PATH" "$SCRIPT_DIR/../lib" >>"$tmp" <<'PY'
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[2])
from gateway_observations import dns_coverage

state = dns_coverage(Path(sys.argv[1]))
status_map = {"off": 0, "ok": 1, "warn": 2, "fail": 3, "unknown": 4}
status = state.get("status", "unknown")
age = state.get("age_seconds", -1)

def number(key, default):
    try:
        return int(state.get(key, default))
    except (TypeError, ValueError):
        return default

print("# HELP pi_gateway_dns_coverage_percent Active devices verified using Pi DNS (-1 unknown)")
print("# TYPE pi_gateway_dns_coverage_percent gauge")
print(f"pi_gateway_dns_coverage_percent {number('coverage_percent', -1)}")
print("# HELP pi_gateway_dns_coverage_status 0 off, 1 ok, 2 warn, 3 fail, 4 unknown")
print("# TYPE pi_gateway_dns_coverage_status gauge")
print(f"pi_gateway_dns_coverage_status {status_map[status]}")
print("# HELP pi_gateway_dns_coverage_active_devices Active devices in coverage denominator")
print("# TYPE pi_gateway_dns_coverage_active_devices gauge")
print(f"pi_gateway_dns_coverage_active_devices {number('active_devices', -1)}")
print("# HELP pi_gateway_dns_coverage_using_pi_dns Devices verified using Pi DNS")
print("# TYPE pi_gateway_dns_coverage_using_pi_dns gauge")
print(f"pi_gateway_dns_coverage_using_pi_dns {number('using_pi_dns', -1)}")
print("# HELP pi_gateway_dns_coverage_protocol_unknown 1 when query protocol is not exposed by AdGuard API")
print("# TYPE pi_gateway_dns_coverage_protocol_unknown gauge")
print(f"pi_gateway_dns_coverage_protocol_unknown {number('protocol_unknown', -1)}")
print("# HELP pi_gateway_dns_coverage_state_age_seconds Age of DNS coverage evidence (-1 unknown)")
print("# TYPE pi_gateway_dns_coverage_state_age_seconds gauge")
print(f"pi_gateway_dns_coverage_state_age_seconds {age}")
PY
rdnss_configured=0
if systemctl is-active --quiet radvd 2>/dev/null \
  && grep -Eq '^[[:space:]]*AdvRDNSSLifetime[[:space:]]+0([[:space:];]|$)' \
    /etc/radvd.conf 2>/dev/null; then
  rdnss_configured=1
fi
cat >>"$tmp" <<EOF
# HELP pi_gateway_ipv6_rdnss_configured 1 when radvd advertises Pi RDNSS and withdraws modem lifetime
# TYPE pi_gateway_ipv6_rdnss_configured gauge
pi_gateway_ipv6_rdnss_configured ${rdnss_configured}
EOF

_install_state_file() {
  local src="$1" dst="$2" mode="${3:-644}" dir stage
  dir="$(dirname "$dst")"
  stage="${dir}/.$(basename "$dst").tmp.$$"
  if [[ "${EUID}" -eq 0 ]] || { [[ -d "$dir" && -w "$dir" ]] && [[ ! -e "$dst" || -w "$dst" ]]; }; then
    install -m "$mode" "$src" "$stage"
    mv -f "$stage" "$dst"
  else
    run_as_needed install -m "$mode" "$src" "$stage"
    run_as_needed mv -f "$stage" "$dst"
  fi
  if [[ -e "$dst" && "$(_owner_of "$dst")" != "$STATE_OWNER" ]]; then
    run_as_needed chown "${STATE_OWNER}:${STATE_OWNER}" "$dst" 2>/dev/null || true
  fi
}

PUBLIC_DIR="$(dirname "$PUBLIC_STATE_JSON")"
_ensure_state_dir "$PUBLIC_DIR" 755
_install_state_file "$tmp" "$METRICS_FILE"
rm -f "$tmp"

# AdGuard metriklerini state.json'dan ONCE guncelle (adguard_blocked_pct taze olsun)
_agh_export="${SCRIPT_DIR}/export-adguard-metrics.sh"
[[ -x "$_agh_export" ]] || _agh_export="${REMOTE_DIR}/scripts/pi/export-adguard-metrics.sh"
if [[ -x "$_agh_export" ]]; then
  REMOTE_DIR="$REMOTE_DIR" bash "$_agh_export" \
    || echo "[export-state] WARN export-adguard-metrics failed" >&2
fi

_log_digest_py="${SCRIPT_DIR}/../lib/log_digest.py"
[[ -f "$_log_digest_py" ]] || _log_digest_py="${REMOTE_DIR}/scripts/lib/log_digest.py"
if [[ -f "$_log_digest_py" ]]; then
  python3 "$_log_digest_py" collect --out "$state_dir/log-digest.json" \
    --prom "$METRICS_DIR/pi_gateway_log_digest.prom" || echo "[export-state] WARN log digest failed" >&2
fi


json_tmp="$(mktemp)"
public_tmp="$(mktemp)"
trap 'rm -f "$json_tmp" "$public_tmp"' EXIT
VM_QUERY_URL="${VM_QUERY_URL:-http://127.0.0.1:${VM_PORT:-9090}}" \
python3 - "$json_tmp" "$STATE_JSON" "$ts" "$degraded" "$ssd_ok" "$docker_ssd" "${root_pct:-}" "${ssd_pct:-}" \
  "$offsite_age" "$drill_age" "$offsite_copy_age" "$probe_json" "$COVERAGE_STATE_PATH" "${OFFSITE_BACKUP_MAX_AGE_DAYS:-7}" \
  "$rdnss_configured" "$drill_failed" "$containerd_ssd" "$METRICS_DIR" "$ssd_fs_errors" \
  "$SCRIPT_DIR/../lib" "$public_tmp" "${LAN_WATCH_ENABLED:-true}" <<'PY'
import json, os, sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[20])
from gateway_observations import dns_coverage, observations, public_state
tmp, path = sys.argv[1], sys.argv[2]
prior = {}
try:
    with open(path, encoding="utf-8") as fh:
        loaded = json.load(fh)
        if isinstance(loaded, dict):
            prior = loaded
except (OSError, TypeError, ValueError, json.JSONDecodeError):
    prior = {}
extra = {}
raw = sys.argv[12] if len(sys.argv) > 12 else "{}"
try:
    extra = json.loads(raw) if raw.strip() else {}
except json.JSONDecodeError:
    extra = {}
coverage = dns_coverage(Path(sys.argv[13]))
coverage_status = coverage.get("status", "unknown")
coverage_age = coverage.get("age_seconds", -1)
data = {
    "ts": sys.argv[3],
    "ts_epoch": int(time.time()),
    "storage_degraded": int(sys.argv[4]),
    "ssd_mount_healthy": int(sys.argv[5]),
    "ssd_fs_errors": int(sys.argv[19]) if len(sys.argv) > 19 else 0,
    "docker_root_on_ssd": int(sys.argv[6]),
    "containerd_on_ssd": int(sys.argv[17]),
    "root_usage_pct": int(sys.argv[7] or 0),
    "ssd_usage_pct": int(sys.argv[8]) if sys.argv[8] else -1,
    "offsite_backup_age_days": int(sys.argv[9]),
    "backup_restore_drill_age_days": int(sys.argv[10]),
    "restic_offsite_copy_age_days": int(sys.argv[11]),
    "dns_coverage_status": coverage_status,
    "dns_coverage_state_age_seconds": coverage_age,
    "dns_coverage_ts": str(coverage.get("ts") or "")[:19],
    "ipv6_rdnss_configured": int(sys.argv[15]),
    "backup_restore_drill_failed": int(sys.argv[16]),
    "ibb_hki": -1,
}
if "last_ssd_incident" in prior and prior["last_ssd_incident"] is not None:
    data["last_ssd_incident"] = prior["last_ssd_incident"]
if coverage_status in ("ok", "warn", "fail"):
    data["dns_coverage_percent"] = int(coverage.get("coverage_percent", -1))
    data["dns_coverage_active_devices"] = int(coverage.get("active_devices", -1))
    data["dns_coverage_using_pi_dns"] = int(coverage.get("using_pi_dns", -1))
    data["dns_coverage_low_activity"] = int(coverage.get("low_activity_count", -1))
    data["dns_coverage_silent"] = int(coverage.get("silent_count", -1))
    data["dns_coverage_conflicts"] = int(coverage.get("conflict_count", -1))
    data["dns_coverage_truncated"] = int(bool(coverage.get("querylog_truncated")))
    data["dns_coverage_protocol_unknown"] = int(coverage.get("protocol_unknown") is not False)
if isinstance(extra, dict):
    for k in (
        "dns_latency_ms",
        "panel_latency_ms",
        "gateway_latency_ms",
        "gateway_up",
        "wan_probe_latency_ms",
        "wan_probe_targets_ok",
        "wan_probe_targets_total",
        "internet_quality_status",
        "internet_quality_code",
        "hosts_online",
        "who_home",
    ):
        if k in extra:
            data[k] = extra[k]

def _prom_val(path, metric_prefix):
    try:
        with open(path, encoding="utf-8") as fh:
            for raw in fh:
                line = raw.strip()
                if not line or line.startswith("#"):
                    continue
                if line.startswith(metric_prefix):
                    return line.split()[-1], line
    except OSError:
        pass
    return None, ""

metrics_dir = sys.argv[18] if len(sys.argv) > 18 else ""
if metrics_dir:
    import re
    v, _ = _prom_val(os.path.join(metrics_dir, "pi_gateway_speedtest.prom"), "pi_gateway_isp_download_mbps ")
    if v is not None:
        try:
            data["isp_download_mbps"] = round(float(v), 1)
        except ValueError:
            pass
    v, _ = _prom_val(os.path.join(metrics_dir, "pi_gateway_speedtest.prom"), "pi_gateway_isp_ping_ms ")
    if v is not None:
        try:
            data["isp_ping_ms"] = int(round(float(v)))
        except ValueError:
            pass
    v, full = _prom_val(os.path.join(metrics_dir, "pi_gateway_ibb.prom"), "pi_gateway_ibb_hki{")
    if v is not None:
        try:
            data["ibb_hki"] = int(round(float(v)))
        except ValueError:
            pass
        m = re.search(r'station="([^"]*)"', full)
        if m:
            data["ibb_station"] = m.group(1)
    v, _ = _prom_val(os.path.join(metrics_dir, "pi_gateway_adguard.prom"), "pi_gateway_adguard_blocked_ratio ")
    if v is not None:
        try:
            data["adguard_blocked_pct"] = round(float(v) * 100.0, 1)
        except ValueError:
            pass

try:
    with open("/sys/class/thermal/thermal_zone0/temp", encoding="utf-8") as fh:
        data["cpu_temp_c"] = round(int(fh.read().strip()) / 1000.0, 1)
except (OSError, ValueError):
    pass

try:
    mem = {}
    with open("/proc/meminfo", encoding="utf-8") as fh:
        for line in fh:
            parts = line.split()
            if len(parts) >= 2 and parts[0].rstrip(":") in ("MemTotal", "MemAvailable"):
                mem[parts[0].rstrip(":")] = int(parts[1])
    if mem.get("MemTotal", 0) > 0 and "MemAvailable" in mem:
        avail = mem["MemAvailable"]
        total = mem["MemTotal"]
        data["ram_avail_mib"] = avail // 1024
        data["ram_used_pct"] = int(round((total - avail) * 100.0 / total))
except (OSError, ValueError):
    pass

watch = sys.argv[22] == "true"
data.update(observations(Path(path).parent, Path(metrics_dir), watch))

faults = []
missing = []
infos = []

if data.get("storage_degraded") == 1 or data.get("ssd_mount_healthy") == 0:
    faults.append("SSD depolama sağlıklı değil")
if data.get("failed_units_count", 0) > 0:
    faults.append(f"{data['failed_units_count']} başarısız systemd birimi var")
if data.get("openbot_active") == 0:
    faults.append("OpenBot servisi aktif değil")
if data.get("openbot_agents_oom_kills", 0) > 0:
    faults.append(f"OpenBot agents OOM kill: {data['openbot_agents_oom_kills']}")
if data.get("internet_quality_status") in ("dns_issue", "lan_issue", "wan_down"):
    iq_map = {"dns_issue": "Yerel DNS yanıt vermiyor", "lan_issue": "Modem/LAN erişilemiyor", "wan_down": "İnternet çıkışı kapalı"}
    faults.append(iq_map[data["internet_quality_status"]])
if data.get("po_dead_letters", 0) > 0:
    faults.append(f"Personal Ops dead-letter: {data['po_dead_letters']}")
if data.get("outbox_unreadable", 0) > 0:
    faults.append(f"Bildirim kuyruğunda {data['outbox_unreadable']} okunamayan kayıt")

if watch and not data["net_intel_source_fresh"]:
    missing.append("Ağ envanteri güncel değil")
elif data["net_intel_modem_missing"]:
    missing.append("Modem envanteri güncel değil")
elif data.get("net_intel_collection_complete") == 0:
    missing.append("Modem istemci taraması kısmi (eksik bölüm)")
if data["net_intel_netalert_missing"]:
    missing.append("NetAlertX taraması güncel değil veya okunamadı")
if data["log_incomplete"]:
    missing.append("Günlük kaynakları eksik")
if data["openbot_active"] < 0:
    missing.append("OpenBot ölçümü güncel değil")
if data["po_gmail_ok"] == 0:
    missing.append("Gmail eşitlemesi güncel değil veya hata verdi")
if data.get("quake_status") == 3:
    missing.append("Deprem kaynaklarına ulaşılamıyor")
if coverage_status == "unknown":
    missing.append("DNS kapsamı doğrulanamadı")

if (os.getenv("ENABLE_RESTIC") or "true") == "true":
    offsite_limit = int(sys.argv[14])
    drill_limit = int(os.getenv("BACKUP_DRILL_MAX_AGE_DAYS") or 30)
    if data["backup_restore_drill_failed"] == 1:
        faults.append("Son yedek geri yükleme tatbikatı başarısız")
    elif drill_limit and not 0 <= data["backup_restore_drill_age_days"] <= drill_limit:
        missing.append("Güncel geri yükleme tatbikatı yok")
    if offsite_limit and not 0 <= data["offsite_backup_age_days"] <= offsite_limit:
        missing.append("Mac yedeği güncel değil")
    elif data.get("backup_sync_pending") == 1:
        infos.append(f"Yeni Pi yedeği ({data['backup_pi_snapshot_id']}) Mac aktarımı bekliyor")

if data.get("internet_quality_status") == "isp_degraded":
    infos.append("Dış erişim kısmi/yavaş")
if data.get("net_intel_unknown", 0) > 0:
    infos.append(f"Ağda {data['net_intel_unknown']} açık MAC etiketi olmayan cihaz var")
if data.get("dns_coverage_status") in ("warn", "fail"):
    infos.append(f"DNS kapsamı %{data.get('dns_coverage_percent', '?')}")

attention = faults + missing + infos
data["fault_items"] = faults
data["fault_count"] = len(faults)
data["missing_evidence_items"] = missing
data["missing_evidence_count"] = len(missing)
data["info_items"] = infos
data["info_count"] = len(infos)
data["attention_items"] = attention
data["attention_count"] = len(attention)
data["attention_summary"] = " | ".join(attention[:5]) if attention else "Sorun tespit edilmedi"

with open(tmp, "w", encoding="utf-8") as f:
    json.dump(data, f, indent=2)
    f.write("\n")
with open(sys.argv[21], "w", encoding="utf-8") as f:
    json.dump(public_state(data), f, indent=2)
    f.write("\n")
PY
_install_state_file "$json_tmp" "$STATE_JSON" 600
_install_state_file "$public_tmp" "$PUBLIC_STATE_JSON"
_ssd_usb_py="${SCRIPT_DIR}/../lib/ssd-usb-metrics.py"
[[ -f "$_ssd_usb_py" ]] || _ssd_usb_py="${REMOTE_DIR}/scripts/lib/ssd-usb-metrics.py"
if [[ -f "$_ssd_usb_py" ]]; then
  python3 "$_ssd_usb_py" update --notify 2>/dev/null || true
  # ponytail: ssd_usb.prom textfile dir'de tek yazar kalir; pi_gateway.prom'a append
  # node-exporter'da "collected before with same name" gather error üretir.
fi
echo "[export-state] OK ${METRICS_FILE}"

# P2 yavaşlama — kartta ms; eşikte alarm
# shellcheck source=../lib/notify.sh
source "$SCRIPT_DIR/../lib/notify.sh"
DNS_LATENCY_WARN_MS="${DNS_LATENCY_WARN_MS:-150}"
PANEL_LATENCY_WARN_MS="${PANEL_LATENCY_WARN_MS:-800}"
read -r dns_ms panel_ms < <(python3 -c 'import json,sys
try:
    d=json.loads(sys.argv[1] or "{}")
except Exception:
    d={}
print(int(d.get("dns_latency_ms", -1) or -1), int(d.get("panel_latency_ms", -1) or -1))' "$probe_json" 2>/dev/null || echo "-1 -1")
slow=0
detail=""
if [[ "$dns_ms" =~ ^[0-9]+$ ]] && (( dns_ms > DNS_LATENCY_WARN_MS )); then
  slow=1
  detail="DNS ${dns_ms}ms (eşik ${DNS_LATENCY_WARN_MS}ms)"
fi
if [[ "$panel_ms" =~ ^[0-9]+$ ]] && (( panel_ms > PANEL_LATENCY_WARN_MS )); then
  slow=1
  detail="${detail:+$detail; }Panel ${panel_ms}ms (eşik ${PANEL_LATENCY_WARN_MS}ms)"
fi
if [[ "$slow" -eq 1 ]]; then
  notify_latency_slow "$(hostname -s 2>/dev/null || echo pi-gateway)" "$detail" || true
elif [[ "$dns_ms" =~ ^[0-9]+$ && "$panel_ms" =~ ^[0-9]+$ ]]; then
  notify_latency_ok || true
fi
