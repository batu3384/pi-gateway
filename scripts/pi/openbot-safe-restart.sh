#!/usr/bin/env bash
# OpenBot'u yalnızca aktif ajan turu yokken güvenle yeniden başlatır ve TMPDIR/otomasyon hazır oluşunu doğrular.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../lib/openbot-paths.sh
source "${SCRIPT_DIR}/../lib/openbot-paths.sh"

OB_DB="$(openbot_db_path)"
AUTO_URL="$(openbot_automation_dir)/url"
FORCE="${1:-}"

log() { printf '[openbot-safe-restart] %s\n' "$*"; }

if [[ "$FORCE" != "--force" && -f "$OB_DB" ]]; then
  active="$(python3 - "$OB_DB" <<'PY'
import sqlite3, sys
c = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True, timeout=5)
print(c.execute("select count(*) from projection_turns where completed_at is null").fetchone()[0])
c.close()
PY
)"
  if [[ "$active" != "0" ]]; then
    log "HATA: Aktif ajan turu var ($active). Bitmesini bekle veya --force kullan." >&2
    exit 1
  fi
fi

log "openbot.service yeniden başlatılıyor"
sudo systemctl restart openbot.service

ready=0
for _ in $(seq 1 60); do
  if systemctl is-active --quiet openbot.service && [[ -s "$AUTO_URL" ]]; then
    url="$(cat "$AUTO_URL" 2>/dev/null || true)"
    if [[ -n "$url" ]] && curl -fsS --max-time 2 "${url%/}/health" >/dev/null 2>&1; then
      ready=1
      break
    fi
  fi
  sleep 2
done

systemctl is-active --quiet openbot.service || { log "HATA: openbot.service aktif değil" >&2; exit 1; }
[[ "$ready" -eq 1 ]] || { log "HATA: OpenBot yerel otomasyon API hazır olmadı (120s zaman aşımı)" >&2; exit 1; }
pid="$(systemctl show -p MainPID --value openbot.service)"
tmpdir_val="$(tr '\0' '\n' <"/proc/${pid}/environ" 2>/dev/null | grep '^TMPDIR=' || true)"
log "OK MainPID=${pid} ${tmpdir_val:-TMPDIR=(unset)}"
