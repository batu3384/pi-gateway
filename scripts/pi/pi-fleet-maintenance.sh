#!/usr/bin/env bash
# Daily low-priority OpenBot fleet maintenance (04:15, serialized with backup lock):
# 1) Deep PRAGMA quick_check(1) on Devin sessions.db (moved out of 2-min watchdog)
# 2) Shared markdown rolling archive + stale SSD tmp cleanup (fleet-shared-rotate.sh)
set -euo pipefail

REMOTE_DIR="${REMOTE_DIR:-/home/${USER:-pi}/pi-gateway}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [[ -f "${SCRIPT_DIR}/../lib/env-file.sh" ]]; then
  # shellcheck source=../lib/env-file.sh
  source "${SCRIPT_DIR}/../lib/env-file.sh"
  read_remote_dotenv || true
fi
if [[ -f "${SCRIPT_DIR}/../lib/stack-health.sh" ]]; then
  # shellcheck source=../lib/stack-health.sh
  source "${SCRIPT_DIR}/../lib/stack-health.sh"
fi
# shellcheck source=../lib/ssd-alive.sh
source "${SCRIPT_DIR}/../lib/ssd-alive.sh"
# shellcheck source=../lib/notify.sh
source "${SCRIPT_DIR}/../lib/notify.sh"

# Serialize with Restic/ssd-fsck using the shared SSD maintenance lock.
ensure_runtime_dir
if ! ssd_maintenance_lock "${FLEET_MAINT_LOCK_WAIT_SEC:-300}"; then
  echo "[fleet-maint] FAIL: shared SSD maintenance lock busy" >&2
  exit 1
fi

failed=0

# 1) Daily deep SQLite integrity check on Devin sessions.db (read-only).
devin_db="${DEVIN_SESSIONS_DB:-/home/${PI_USER:-batu}/.local/share/devin/cli/sessions.db}"
devin_err=""
if [[ ! -f "$devin_db" ]]; then
  if systemctl is-active --quiet openbot.service 2>/dev/null; then
    devin_err="sessions.db bulunamadı: ${devin_db}"
  fi
else
  devin_err="$(python3 - "$devin_db" <<'PY' 2>/dev/null || echo "sessions.db quick_check okunamadı"
import sqlite3, sys
try:
    con = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True, timeout=10)
    res = con.execute("PRAGMA quick_check(1)").fetchone()
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    con.close()
    if not res or res[0] != "ok":
        print(f"sessions.db bozuk: {res[0] if res else 'boş'}")
    elif "sessions" not in tables:
        print("sessions.db şeması eksik (sessions tablosu yok)")
except Exception as exc:
    print(f"sessions.db quick_check hatası: {exc}")
PY
)"
fi
if [[ -n "$devin_err" ]]; then
  notify_send_with_transition "maint-devin-db" "fail" "Devin oturum veritabanı derin kontrol hatası" "• ${devin_err}" || true
  echo "[fleet-maint] FAIL devin-db: ${devin_err}" >&2
  failed=1
else
  notify_send_with_transition "maint-devin-db" "ok" "Devin oturum veritabanı derin kontrol — düzeldi" "" || true
  echo "[fleet-maint] OK devin-db quick_check"
fi

# 2) Shared markdown rolling archive + safe stale SSD TMPDIR cleanup.
rotate_script="${SCRIPT_DIR}/fleet-shared-rotate.sh"
[[ -x "$rotate_script" ]] || rotate_script="${REMOTE_DIR}/scripts/pi/fleet-shared-rotate.sh"
if [[ -x "$rotate_script" ]]; then
  if ! bash "$rotate_script"; then
    echo "[fleet-maint] FAIL fleet-shared-rotate.sh" >&2
    failed=1
  fi
else
  echo "[fleet-maint] FAIL fleet-shared-rotate.sh bulunamadı" >&2
  failed=1
fi

if [[ "$failed" -eq 0 ]]; then
  _stamp="${FLEET_MAINT_STAMP:-/var/lib/pi-gateway/last-fleet-maintenance}"
  mkdir -p "$(dirname "$_stamp")" 2>/dev/null || true
  printf '%s\n' "$(date -Iseconds)" >"${_stamp}.tmp.$$" 2>/dev/null \
    && mv -f "${_stamp}.tmp.$$" "$_stamp" 2>/dev/null || true
fi

exit "$failed"
