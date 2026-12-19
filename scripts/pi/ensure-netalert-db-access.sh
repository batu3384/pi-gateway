#!/usr/bin/env bash
# NetAlertX app.db — host (netalert-new-device-notify / Jarvis) okuma izni.
# Kök neden: container PGID=host grubu (.env NETALERTX_GID); chown 20211:host.
set -euo pipefail
REMOTE_DIR="${REMOTE_DIR:-/home/${USER}/pi-gateway}"
DATA_DIR="${NETALERTX_DATA:-${REMOTE_DIR}/data/netalertx}"
DB_DIR="${DATA_DIR}/db"
DB_FILE="${DB_DIR}/app.db"
_pi_u="${USER:-pi}"
_pi_g="$(id -g)"
_pi_gn="$(id -gn)"

[[ -d "$DB_DIR" ]] || exit 0

_run() {
  if "$@" 2>/dev/null; then return 0; fi
  sudo "$@"
}

_db_integrity_ok() {
  local p="$1"
  [[ -f "$p" ]] || return 0
  python3 - "$p" <<'PY'
import sqlite3
import sys

path = sys.argv[1]
try:
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    row = con.execute("PRAGMA integrity_check").fetchone()
    con.close()
except sqlite3.Error:
    raise SystemExit(1)
raise SystemExit(0 if row and row[0] == "ok" else 1)
PY
}

_running="$(docker inspect -f '{{.State.Running}}' netalertx)" || {
  echo "[ensure-netalert-db] Konteyner durumu bilinmiyor; veritabanına dokunulmadı" >&2
  exit 1
}
[[ "$_running" == "true" || "$_running" == "false" ]] || exit 1
if [[ "$_running" == false ]] && ! _db_integrity_ok "$DB_FILE"; then
  # Read failures include permissions and locks. Never replace the operator's history.
  echo "[ensure-netalert-db] app.db bütünlüğü doğrulanamadı; dosyalar yerinde korundu" >&2
  exit 1
fi

# Canlı sqlite chown/chmod = malformed (WAL). Yalnız dururken.
if [[ "${_running}" != "true" ]]; then
  if command -v setfacl >/dev/null 2>&1; then
    _run setfacl -b "$DB_DIR" 2>/dev/null || true
    for f in "$DB_DIR"/app.db "$DB_DIR"/app.db-wal "$DB_DIR"/app.db-shm; do
      [[ -e "$f" ]] && _run setfacl -b "$f" 2>/dev/null || true
    done
  fi

  _run chown "20211:${_pi_gn}" "$DB_DIR"
  _run chmod 775 "$DB_DIR"

  fix_one() {
    local p="$1"
    [[ -e "$p" ]] || return 0
    _run chown "20211:${_pi_gn}" "$p"
    _run chmod 660 "$p"
  }

  for f in "$DB_DIR"/app.db "$DB_DIR"/app.db-wal "$DB_DIR"/app.db-shm; do
    fix_one "$f"
  done
fi

# app.conf PHP (uid 20211) okumali — batu:0600 kalirsa UI 500 (2026-11-16 olayı).
CONF_DIR="${DATA_DIR}/config"
CONF_FILE="${CONF_DIR}/app.conf"
if [[ -f "$CONF_FILE" ]]; then
  _conf_owner="$(stat -c %u "$CONF_FILE" 2>/dev/null || echo "?")"
  if [[ "$_conf_owner" != "20211" ]]; then
    _run chown "20211:${_pi_gn}" "$CONF_FILE"
    _run chmod 600 "$CONF_FILE"
    echo "[ensure-netalert-db] app.conf sahipligi duzeltildi ($_conf_owner -> 20211)"
  fi
fi

if [[ "$_running" == false ]]; then
  docker start netalertx >/dev/null
fi

[[ -f "$DB_FILE" ]] || {
  echo "[ensure-netalert-db] app.db yok — NetAlertX olusturacak"
  exit 0
}
[[ -r "$DB_FILE" ]] || {
  echo "[ensure-netalert-db] HATA: app.db okunamiyor ($DB_FILE) — NETALERTX_GID=${_pi_g} .env + netalertx recreate" >&2
  exit 1
}
