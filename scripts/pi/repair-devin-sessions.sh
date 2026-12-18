#!/usr/bin/env bash
# Devin CLI sessions.db bütünlük kurtarma ve SSD taşıma betiği.
# Hiçbir dosyayı silmez; bozuk/eski kopyaları SSD yedek klasöründe arşivler.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../lib/openbot-paths.sh
source "${SCRIPT_DIR}/../lib/openbot-paths.sh"

DATA_ROOT="$(openbot_data_root)"
OB_DB="$(openbot_db_path)"
CLI_DIR="${HOME}/.local/share/devin/cli"
SSD_CLI="${DATA_ROOT}/devin-cli"
FORCE="${1:-}"

log() { printf '[repair-devin-sessions] %s\n' "$*"; }

if [[ ! -d "$DATA_ROOT" ]]; then
  log "HATA: SSD veri kökü bulunamadı: $DATA_ROOT" >&2
  exit 1
fi

if [[ "$FORCE" != "--force" && -f "$OB_DB" ]]; then
  active="$(python3 - "$OB_DB" <<'PY'
import sqlite3, sys
c = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True, timeout=5)
print(c.execute("select count(*) from projection_turns where completed_at is null").fetchone()[0])
c.close()
PY
)"
  if [[ "$active" != "0" ]]; then
    log "HATA: Aktif OpenBot turu var ($active). Bitmesini bekle veya --force kullan." >&2
    exit 1
  fi
fi

was_openbot_active=0
was_reminders_active=0
systemctl is-active --quiet openbot.service 2>/dev/null && was_openbot_active=1
systemctl is-active --quiet pi-personal-reminders.timer 2>/dev/null && was_reminders_active=1
restore_services_on_err() {
  local rc=$?
  log "HATA (rc=${rc}) — durdurulan servisler geri başlatılıyor" >&2
  [[ "$was_openbot_active" -eq 1 ]] && sudo systemctl start openbot.service 2>/dev/null || true
  [[ "$was_reminders_active" -eq 1 ]] && sudo systemctl start pi-personal-reminders.timer 2>/dev/null || true
  exit "$rc"
}
trap restore_services_on_err ERR

log "pi-personal-reminders.timer ve openbot.service durduruluyor"
sudo systemctl stop pi-personal-reminders.timer pi-personal-reminders.service 2>/dev/null || true
sudo systemctl stop openbot.service

writers_stopped=0
for _ in $(seq 1 15); do
  if ! pgrep -f 'devin.*acp|openbot-hosted' >/dev/null 2>&1; then
    writers_stopped=1
    break
  fi
  sleep 1
done
if [[ "$writers_stopped" -ne 1 ]]; then
  log "HATA: devin/openbot yazıcı süreçleri 15s içinde durmadı — arşivleme iptal" >&2
  exit 1
fi

ARCHIVE="${DATA_ROOT}/backups/devin-sessions-archive-$(date +%Y%m%d-%H%M%S)"
mkdir -p "$ARCHIVE"

REAL_CLI="$CLI_DIR"
[[ -L "$CLI_DIR" ]] && REAL_CLI="$(readlink -f "$CLI_DIR")"

log "sessions.db arşivleniyor (silinmiyor): $ARCHIVE"
for f in sessions.db sessions.db-wal sessions.db-shm; do
  if [[ -e "${REAL_CLI}/${f}" ]]; then
    mv "${REAL_CLI}/${f}" "${ARCHIVE}/${f}"
    log "arşivlendi: ${f}"
  fi
done

if [[ -L "$CLI_DIR" && "$(readlink -f "$CLI_DIR")" == "$SSD_CLI" ]]; then
  log "Devin CLI dizini zaten SSD'de: $SSD_CLI"
else
  log "Devin CLI dizini SSD'ye taşınıyor: $SSD_CLI"
  mkdir -p "$SSD_CLI"
  if [[ -d "$CLI_DIR" ]]; then
    rsync -aH "${CLI_DIR}/" "${SSD_CLI}/"
    mv "$CLI_DIR" "${ARCHIVE}/cli-sd-orig"
  fi
  mkdir -p "$(dirname "$CLI_DIR")"
  ln -s "$SSD_CLI" "$CLI_DIR"
fi

log "openbot.service ve pi-personal-reminders.timer başlatılıyor"
sudo systemctl reset-failed pi-personal-reminders.service 2>/dev/null || true
sudo systemctl start openbot.service
sleep 6
systemctl is-active --quiet openbot.service || {
  log "HATA: openbot.service başlamadı" >&2
  exit 1
}
sudo systemctl start pi-personal-reminders.timer 2>/dev/null || true

trap - ERR
log "OK — arşiv: $ARCHIVE | SSD hedef: $(readlink -f "$CLI_DIR")"
