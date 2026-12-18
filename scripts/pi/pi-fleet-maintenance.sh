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
# shellcheck source=../lib/notify.sh
source "${SCRIPT_DIR}/../lib/notify.sh"

# Never overlap with Restic/SSD maintenance lock.
LOCK_FILE="/run/pi-gateway/ssd-maint.lock"
mkdir -p /run/pi-gateway 2>/dev/null || true
exec 9>"$LOCK_FILE" 2>/dev/null || true
if ! flock -w 300 9 2>/dev/null; then
  echo "[fleet-maint] SKIP: ssd-maint.lock busy" >&2
  exit 0
fi

# 1) Daily deep SQLite integrity check on Devin sessions.db (read-only).
devin_db="/home/${PI_USER:-batu}/.local/share/devin/cli/sessions.db"
devin_err=""
if [[ -f "$devin_db" ]]; then
  devin_err="$(python3 - "$devin_db" <<'PY' 2>/dev/null || echo "sessions.db quick_check okunamadı"
import sqlite3, sys
try:
    con = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True, timeout=10)
    res = con.execute("PRAGMA quick_check(1)").fetchone()
    con.close()
    if not res or res[0] != "ok":
        print(f"sessions.db bozuk: {res[0] if res else 'boş'}")
except Exception as exc:
    print(f"sessions.db quick_check hatası: {exc}")
PY
)"
fi
if [[ -n "$devin_err" ]]; then
  notify_send_with_transition "maint-devin-db" "fail" "Devin oturum veritabanı derin kontrol hatası" "• ${devin_err}" || true
  echo "[fleet-maint] FAIL devin-db: ${devin_err}" >&2
else
  notify_send_with_transition "maint-devin-db" "ok" "Devin oturum veritabanı derin kontrol — düzeldi" "" || true
  echo "[fleet-maint] OK devin-db quick_check"
fi

# 2) Shared markdown rolling archive + stale SSD TMPDIR cleanup.
rotate_script="${SCRIPT_DIR}/fleet-shared-rotate.sh"
[[ -x "$rotate_script" ]] || rotate_script="${REMOTE_DIR}/scripts/pi/fleet-shared-rotate.sh"
if [[ -x "$rotate_script" ]]; then
  bash "$rotate_script"
fi

exit 0
