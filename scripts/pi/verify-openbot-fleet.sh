#!/usr/bin/env bash
# Heimdall filo + uyarı yolu smoke (Pi üzerinde).
set -euo pipefail
REMOTE_DIR="${REMOTE_DIR:-/home/${USER}/pi-gateway}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../lib/openbot-paths.sh
source "${SCRIPT_DIR}/../lib/openbot-paths.sh"
# shellcheck source=../lib/env-file.sh
source "${SCRIPT_DIR}/../lib/env-file.sh"
read_remote_dotenv || true

failures=()
ok() { echo "[fleet-verify] OK $*"; }
bad() { failures+=("$1"); echo "[fleet-verify] FAIL $1" >&2; }

need() {
  command -v "$1" >/dev/null 2>&1 || bad "komut yok: $1"
}

need systemctl
need python3

systemctl is-active --quiet openbot.service && ok "openbot.service" || bad "openbot.service aktif değil"

auto_dir="$(openbot_automation_dir)"
_auto_wait=0
while [[ ! -f "${auto_dir}/url" || ! -f "${auto_dir}/headers" ]]; do
  ((_auto_wait++ >= 30)) && break
  sleep 2
done
[[ -f "${auto_dir}/url" && -f "${auto_dir}/headers" ]] && ok "automation dosyaları" \
  || bad "automation yok ($auto_dir) — openbot restart sonrası ~1 dk bekleyin"

db="$(openbot_db_path)"
[[ -f "$db" ]] || bad "openbot.db yok"

python3 - "$db" "$(openbot_data_root)" <<'PY' || bad "ajan doğrulama"
import json, sqlite3, sys
from pathlib import Path
db = sys.argv[1]
con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
agents = [json.loads(row[0]) for row in con.execute("select agent_json from projection_agents")]
jarvis = [a for a in agents if a.get("name") == "Jarvis"]
if len(jarvis) != 1 or not jarvis[0].get("allowAutomation") or jarvis[0].get("notifications") is False:
    sys.exit("Jarvis automation unavailable or ambiguous")
routines = con.execute("select count(*) from projection_agent_routines where active=1").fetchone()[0]
recent_err = con.execute(
    """select count(*) from projection_routine_runs
       where status='failed'
         and datetime(created_at) >= datetime('now', '-24 hours')
         and (error like '%not downloaded%' or error like '%version cannot be read%'
              or error like '%service_manager_unavailable%')"""
).fetchone()[0]
if recent_err > 0:
    print(f"WARN son 24s provider kaynaklı {recent_err} rutin hatası (openbot.db)", file=sys.stderr)
print(f"OK agents={len(agents)} routines={routines} recent_provider_errs={recent_err}")
root = Path(sys.argv[2]).resolve()
fleet = root / "fleet/shared"
shared = root / "OpenBot/Shared"
for name in ("weekly_plan.md", "tech_radar.md", "culture_library.md", "english_log.md",
             "career_pipeline.md", "system_health.md", "user_profile.md"):
    left, right = fleet / name, shared / name
    if not (left.is_symlink() or right.is_symlink() or (left.exists() and right.exists())):
        continue
    if not (left.is_file() and right.is_file() and left.samefile(right)
            and left.resolve() in (left, right)):
        sys.exit(f"Shared document split or invalid link: {name}")
PY

for helper in jarvis-health-brief.sh render-ultron-pdf.sh fleet-shared-rotate.sh; do
  if [[ -x "${SCRIPT_DIR}/${helper}" || -x "${REMOTE_DIR}/scripts/pi/${helper}" ]]; then
    ok "helper ${helper}"
  else
    bad "helper eksik/çalıştırılabilir değil: ${helper}"
  fi
done

case "${NOTIFY_BACKEND:-openbot}" in
  openbot|both) ok "NOTIFY_BACKEND=${NOTIFY_BACKEND:-openbot}" ;;
  *) bad "NOTIFY_BACKEND=${NOTIFY_BACKEND:-?}" ;;
esac
[[ "${OPENBOT_JARVIS_AUTOMATION:-}" == "true" ]] && ok "OPENBOT_JARVIS_AUTOMATION" \
  || bad "OPENBOT_JARVIS_AUTOMATION kapalı"
if [[ "${OPENBOT_ALERT_MODE:-routine}" == routine ]]; then
  if OPENBOT_STATE_DIR="$(openbot_state_dir)" python3 "${SCRIPT_DIR}/sync-fleet-routines.py" --check-alert; then
    ok "Heimdall olayları (paused, separate routine thread)"
  else
    bad "Heimdall alert routine missing or changed"
  fi
fi
if OPENBOT_STATE_DIR="$(openbot_state_dir)" python3 "${SCRIPT_DIR}/sync-fleet-routines.py" --check-runtime; then
  ok "Rutin olayları ve tetikler"
else
  bad "Rutin olayı eksik, tetik gecikmiş veya aynı isimde aktif rutin var"
fi
if [[ -f "$(openbot_data_root)/OpenBot/Shared/Data/personal-ops.db" ]]; then
  systemctl is-active --quiet pi-personal-reminders.timer && ok "Personal Ops timer" \
    || bad "pi-personal-reminders.timer etkin değil"
  if systemctl is-failed --quiet pi-personal-reminders.service; then
    bad "Personal Ops bildirim servisi başarısız"
  fi
fi
if [[ -s "$auto_dir/url" && -s "$auto_dir/headers" ]]; then
  if OPENBOT_STATE_DIR="$(openbot_state_dir)" python3 -B - "$SCRIPT_DIR/../lib/notify-outbox.py" <<'PY'
import runpy, sys

try:
    transport = runpy.run_path(sys.argv[1])["Transport"]()
    if not transport.routine_id:
        transport._agent(transport.raw_agent_id, "Jarvis")
except Exception as exc:
    sys.exit(f"OpenBot automation unavailable: {type(exc).__name__}")
PY
  then
    ok "automation transport"
  else
    bad "automation transport"
  fi
else
  bad "automation dosyaları boş veya eksik"
fi

systemctl is-enabled --quiet pi-fleet-watchdog.timer 2>/dev/null && ok "watchdog timer" \
  || bad "pi-fleet-watchdog.timer kapalı"
systemctl is-enabled --quiet pi-fleet-maintenance.timer 2>/dev/null && ok "maintenance timer" \
  || echo "[fleet-verify] INFO pi-fleet-maintenance.timer henüz etkin değil"

if command -v journalctl >/dev/null 2>&1; then
  _diag_summary="$(journalctl -u openbot.service --since '24 hours ago' --no-pager -o cat 2>/dev/null | python3 -c '
import sys
counts = {"session_load_err": 0, "set_config_option": 0, "host_memory_low": 0, "acp_stopped": 0}
for ln in sys.stdin:
    low = ln.lower()
    if "session/load" in low and ("internal error" in low or "error" in low): counts["session_load_err"] += 1
    if "session/set_config_option" in low and "error" in low: counts["set_config_option"] += 1
    if "host_memory_low" in low: counts["host_memory_low"] += 1
    if "acp connection is not running" in low or "devin_exited" in low: counts["acp_stopped"] += 1
print(" ".join(f"{k}={v}" for k, v in counts.items()))
' 2>/dev/null || true)"
  [[ -n "${_diag_summary:-}" ]] && echo "[fleet-verify] 24h provider diagnostics: ${_diag_summary}"
fi

if ((${#failures[@]})); then
  printf '[fleet-verify] %s hata\n' "${#failures[@]}" >&2
  exit 1
fi
echo "[fleet-verify] altyapı kontrolü tamamlandı; sağlayıcı oturumu sınanmadı"
exit 0