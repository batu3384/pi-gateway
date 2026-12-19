#!/usr/bin/env bash
# OpenBot operational reports and confirmed recovery.
set -euo pipefail
REMOTE_DIR="${REMOTE_DIR:-/home/${USER}/pi-gateway}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
STDOUT_MODE=0
if [[ "${1:-}" == "--stdout" ]]; then
  STDOUT_MODE=1
  shift
fi
CMD="${1:-}"
SUB="${2:-}"
RECOVER_PENDING="${OPS_RECOVER_PENDING:-/var/lib/pi-gateway/ops-recover-pending}"
RECOVER_LAST="${OPS_RECOVER_LAST:-/run/pi-gateway/ops-recover.last}"
RECOVER_COOLDOWN_SEC="${TELEGRAM_RECOVER_COOLDOWN_SEC:-300}"
RECOVER_CONFIRM_SEC="${TELEGRAM_RECOVER_CONFIRM_SEC:-60}"
# shellcheck source=../lib/env-file.sh
source "$SCRIPT_DIR/../lib/env-file.sh"
read_remote_dotenv || { echo "[ops-report] HATA: .env" >&2; exit 1; }
# shellcheck source=../lib/notify.sh
source "$SCRIPT_DIR/../lib/notify.sh"
log() { echo "[ops-report] $*"; }

if [[ "$STDOUT_MODE" -eq 0 ]]; then
  notify_enabled || { log "OpenBot bildirimi kapalı"; exit 1; }
fi
[[ -n "$CMD" ]] || { log "Kullanim: $0 [--stdout] dns|ssd|backup|adguard|turns|network|modem|logs|recover [onay]"; exit 1; }

_send() {
  local text="$1"
  if [[ "$STDOUT_MODE" -eq 1 ]]; then
    python3 - "$text" <<'PY'
import html, re, sys
raw = sys.argv[1]
plain = re.sub(r"</?(?:b|i|code|pre|strong|em)>", "", raw)
print(html.unescape(plain))
PY
    return 0
  fi
  notify_send_message "$text" "HTML"
}

_cmd_adguard() {
  source "$SCRIPT_DIR/../lib/unbound-dnssec.sh"
  local dns="doğrulanamadı" config="bilinmiyor" panel
  panel="$(notify_panel_url dns)" || return 1
  if dns_positive_a_ok "${PI_STATIC_IP:-127.0.0.1}" 53 2; then dns="A yanıtı doğrulandı"; fi
  if systemctl is-failed --quiet pi-gateway-adguard-config.service; then
    config="başarısız"
  elif systemctl is-active --quiet pi-gateway-adguard-config.service; then
    config="aktif"
  fi
  printf 'AdGuard: %s\nDNS: %s\nYapılandırma görevi: %s\n' "$panel" "$dns" "$config"
  echo "Parola sohbetten okunmaz. Kayıtlı giriş için cihazındaki parola yöneticisini kullan."
}

_cmd_turns() {
  source "$SCRIPT_DIR/../lib/openbot-paths.sh"
  python3 -B - "$(openbot_db_path)" <<'PY'
import sqlite3, sys
from pathlib import Path

db = sqlite3.connect(Path(sys.argv[1]).resolve().as_uri() + "?mode=ro", uri=True, timeout=3)
rows = db.execute("""
    SELECT status, count(*) FROM projection_turns
    WHERE datetime(started_at) >= datetime('now','-7 days')
    GROUP BY status
""")
counts = dict(rows)
db.close()
print("Son 7 günde başlayan turlar: " + ", ".join(
    f"{key}={counts.get(key, 0)}" for key in ("completed", "failed", "interrupted", "running")))
PY
}

_cmd_dns() {
  local state="${ADGUARD_DNS_COVERAGE_STATE_PATH:-/var/lib/pi-gateway/dns-coverage-state.json}"
  python3 - "$state" "$SCRIPT_DIR/../lib" <<'PY'
import html, sys
from pathlib import Path
sys.path.insert(0, sys.argv[2])
from gateway_observations import dns_coverage
st = dns_coverage(Path(sys.argv[1]))
pct = st.get("coverage_percent", -1)
active = st.get("active_devices", -1)
using = st.get("using_pi_dns", -1)
status = st.get("status", "unknown")
lines = ["<b>DNS kapsam</b>"]
if pct >= 0:
    lines.append(f"Doğrulanan: <b>{using}/{active}</b> (%{pct}) — durum <code>{html.escape(str(status))}</code>")
else:
    lines.append("DNS kapsam denetimi kapalı." if status == "off" else "Güncel DNS kapsam kanıtı yok.")
lines.append("")
lines.append("<i>Bypass:</i> make audit-dns · <i>Kart:</i> /menu")
print("\n".join(lines))
PY
}

_cmd_ssd() {
  python3 - <<'PY'
import html, json, subprocess
from pathlib import Path

def ok_mount() -> bool:
    try:
        subprocess.run(["mountpoint", "-q", "/mnt/ssd"], check=True, timeout=3)
        return True
    except (subprocess.CalledProcessError, OSError, ValueError):
        return False

st = {}
p = Path("/var/lib/pi-gateway/ssd-usb-metrics-state.json")
if p.is_file():
    try:
        st = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        pass
lines = ["<b>SSD / USB</b>", f"Mount: <code>{'OK' if ok_mount() else 'YOK'}</code>"]
if st:
    if st.get("crc") is not None:
        lines.append(f"CRC: <code>{st['crc']}</code> (Δ{st.get('crc_delta', 0)})")
    lines.append(
        f"24s: reset <code>{st.get('usb_resets_24h', 0)}</code> · I/O <code>{st.get('io_errors_24h', 0)}</code>"
    )
lines.append("")
lines.append("<i>Kurtarma:</i> /recover → /recover onay")
print("\n".join(lines))
PY
}

_cmd_backup() {
  # shellcheck source=../lib/images.sh
  source "$SCRIPT_DIR/../lib/images.sh"
  RESTIC_IMAGE="${RESTIC_IMAGE:-$(pg_compose_image restic || true)}"
  export RESTIC_OFFSITE_ENABLED RESTIC_REPOSITORY RESTIC_PASSWORD RESTIC_IMAGE
  python3 - <<'PY'
import html, json, os, subprocess, tempfile, time
from pathlib import Path

def age_days(path: str) -> int:
    p = Path(path)
    if not p.is_file():
        return -1
    return int((time.time() - p.stat().st_mtime) // 86400)

offsite = age_days("/var/lib/pi-gateway/last-offsite-backup")
cloud = age_days("/var/lib/pi-gateway/last-restic-offsite-copy")
lines = ["<b>Yedek</b>"]
lines.append(f"Mac offsite: <code>{offsite if offsite >= 0 else 'yok'} gün</code>")
if os.environ.get("RESTIC_OFFSITE_ENABLED", "false").lower() == "true":
    lines.append(f"B2/R2: <code>{cloud if cloud >= 0 else 'yok'} gün</code>")
else:
    lines.append("B2/R2: <code>kapalı</code>")
repo = os.environ.get("RESTIC_REPOSITORY", "/mnt/ssd/pi-gateway-data/backups/restic")
pwd = os.environ.get("RESTIC_PASSWORD", "")
image = os.environ.get("RESTIC_IMAGE", "")
if pwd and image and Path(repo).is_dir():
    env_fd, env_path = tempfile.mkstemp(prefix="restic-env-", text=True)
    cname = f"pi-gateway-restic-ops-{os.getpid()}"
    try:
        with os.fdopen(env_fd, "w", encoding="utf-8") as fh:
            fh.write(f"RESTIC_PASSWORD={pwd}\n")
        raw = subprocess.check_output(
            [
                "docker", "run", "--rm", "--name", cname, "--network", "none",
                "--env-file", env_path,
                "-e", "RESTIC_REPOSITORY=local:/repo",
                "-v", f"{repo}:/repo:ro",
                image, "--no-lock", "snapshots", "--group-by", "", "--latest", "1", "--json",
            ],
            text=True, timeout=30, stderr=subprocess.DEVNULL,
        ).strip()
        snaps = json.loads(raw) if raw else []
        if isinstance(snaps, list) and snaps:
            latest = max(snaps, key=lambda s: str(s.get("time") or ""))
            sid = str(latest.get("short_id") or latest.get("id") or "?")[:8]
            ts = str(latest.get("time") or "")[:19].replace("T", " ")
            npaths = len(latest.get("paths") or [])
            lines.append(
                f"Son snapshot: <code>{html.escape(sid)}</code> · {html.escape(ts)} ({npaths} yol)"
            )
    except subprocess.TimeoutExpired:
        subprocess.run(
            ["docker", "rm", "-f", cname],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
        )
    except (subprocess.SubprocessError, OSError, ValueError):
        pass
    finally:
        try:
            os.unlink(env_path)
        except OSError:
            pass
lines.append("")
lines.append("<i>Mac:</i> <code>make backup-pull</code>")
print("\n".join(lines))
PY
}

_recover_lockdir() {
  if mkdir -p /run/pi-gateway 2>/dev/null && [[ -w /run/pi-gateway ]]; then
    echo "/run/pi-gateway/ops-recover.lock"
  else
    echo "/tmp/pi-gateway-ops-recover.lock"
  fi
}

_recover_lock() {
  local lockdir
  lockdir="$(_recover_lockdir)"
  if mkdir "$lockdir" 2>/dev/null; then
    return 0
  fi
  local mtime now
  mtime="$(stat -c %Y "$lockdir" 2>/dev/null || echo 0)"
  now="$(date +%s)"
  if (( now - mtime > RECOVER_COOLDOWN_SEC )); then
    rmdir "$lockdir" 2>/dev/null && mkdir "$lockdir" 2>/dev/null && return 0
  fi
  return 1
}

_recover_unlock() {
  rmdir "$(_recover_lockdir)" 2>/dev/null || true
}

_cmd_recover() {
  local confirm="${1:-}"
  local repair="${REMOTE_DIR}/scripts/pi/repair-post-ssd-recovery.sh"
  [[ -x "$repair" ]] || { _send $'<b>Kurtarma</b>\n\nrepair script yok.'; return 1; }

  if [[ "$confirm" != "onay" && "$confirm" != "confirm" ]]; then
    mkdir -p "$(dirname "$RECOVER_PENDING")" 2>/dev/null || true
    if ! date +%s >"$RECOVER_PENDING" 2>/dev/null; then
      RECOVER_PENDING="/run/pi-gateway/ops-recover-pending"
      mkdir -p /run/pi-gateway 2>/dev/null || true
      date +%s >"$RECOVER_PENDING"
    fi
    _send "<b>🛠️ SSD Kurtarma</b>

Depolama ve Docker kurtarması servisleri kesintiye uğratabilir. Restic etkinse budama yapılmadan yedek alınır. Bu işlem geri yükleme testi değildir.

Onay için <b>60 sn</b> içinde gönderin: <code>/recover onay</code>"
    return 0
  fi

  local pending_ts now last_ts
  if [[ ! -f "$RECOVER_PENDING" && -f "/run/pi-gateway/ops-recover-pending" ]]; then
    RECOVER_PENDING="/run/pi-gateway/ops-recover-pending"
  fi
  pending_ts="$(cat "$RECOVER_PENDING" 2>/dev/null || echo 0)"
  now="$(date +%s)"
  if (( now - pending_ts > RECOVER_CONFIRM_SEC )); then
    _send $'<b>🛠️ Kurtarma</b>\n\nOnay süresi doldu. Önce <code>/recover</code> gönderin.'
    return 1
  fi
  rm -f "$RECOVER_PENDING" 2>/dev/null || true

  last_ts="$(cat "$RECOVER_LAST" 2>/dev/null || echo 0)"
  if [[ "$last_ts" =~ ^[0-9]+$ ]] && (( now - last_ts < RECOVER_COOLDOWN_SEC )); then
    _send "<b>Kurtarma</b>

Yakın zamanda çalıştı (${RECOVER_COOLDOWN_SEC}s bekle)."
    return 1
  fi

  if ! _recover_lock; then
    _send "<b>Kurtarma</b>

Kurtarma şu an çalışıyor."
    return 1
  fi
  date +%s >"$RECOVER_LAST" 2>/dev/null || true

  if [[ "$STDOUT_MODE" -eq 0 ]]; then
    _send $'<b>SSD kurtarma</b>\n\nYazılımsal onarım başlatıldı…'
  fi
  local rc=0
  export REMOTE_DIR
  if ! mountpoint -q /mnt/ssd 2>/dev/null || [[ -f /run/pi-gateway/storage-degraded ]]; then
    if [[ -x "${REMOTE_DIR}/scripts/pi/ssd-health.sh" ]]; then
      SSD_HEALTH_AUTO=true bash "${REMOTE_DIR}/scripts/pi/ssd-health.sh" >/dev/null 2>&1 || rc=1
    fi
    if [[ -x "${REMOTE_DIR}/scripts/pi/recover-stack.sh" ]]; then
      bash "${REMOTE_DIR}/scripts/pi/recover-stack.sh" >/dev/null 2>&1 || rc=1
    fi
  fi
  if [[ "$rc" -eq 0 ]] && bash "$repair" >/dev/null 2>&1; then
    _send $'<b>SSD kurtarma</b>\n\n✅ Tamamlandı.'
    _recover_unlock
    return 0
  fi
  _send $'<b>SSD kurtarma</b>\n\n⚠️ Kısmi — journalctl bak.'
  _recover_unlock
  return 1
}

_cmd_modem() {
  if [[ "${MODEM_INVENTORY_ENABLED:-false}" != true ]]; then
    echo "Modem envanteri kapalı."
    return 0
  fi
  case "$(systemctl show pi-gateway-modem-inventory.service -p Result --value 2>/dev/null || true)" in
    success) ;;
    "") echo "Son eşitleme sonucu okunamadı." ;;
    *) echo "Son eşitleme başarısız. Önceki kayıt güncellik süresi içinde kullanılabilir." ;;
  esac
  REMOTE_DIR="$REMOTE_DIR" python3 -B "$SCRIPT_DIR/../lib/modem_inventory.py" report
}

_cmd_network() {
  local py="${SCRIPT_DIR}/../lib/network_intel.py"
  local dir
  dir="$(dirname "${PI_GATEWAY_STATE_JSON:-/var/lib/pi-gateway/state.json}")"
  [[ -f "$py" ]] || py="${REMOTE_DIR}/scripts/lib/network_intel.py"
  python3 "$py" report --summary "$dir/network-intel-summary.json" --db "$dir/network-intel.db"
}

_cmd_logs() {
  local py="${SCRIPT_DIR}/../lib/log_digest.py"
  [[ -f "$py" ]] || py="${REMOTE_DIR}/scripts/lib/log_digest.py"
  python3 "$py" report --out "$(dirname "${PI_GATEWAY_STATE_JSON:-/var/lib/pi-gateway/state.json}")/log-digest.json"
}

case "$CMD" in
  adguard|turns|network|modem|logs)
    report="$("_cmd_$CMD")" || { log "Rapor alınamadı: $CMD"; exit 1; }
    _send "$report" ;;
  dns) _send "$(_cmd_dns)" ;;
  ssd) _send "$(_cmd_ssd)" ;;
  backup) _send "$(_cmd_backup)" ;;
  recover) _cmd_recover "$SUB" ;;
  *)
    log "Bilinmeyen: $CMD"
    exit 1
    ;;
esac
if [[ "$STDOUT_MODE" -eq 0 ]]; then
  log "OK $CMD"
fi
