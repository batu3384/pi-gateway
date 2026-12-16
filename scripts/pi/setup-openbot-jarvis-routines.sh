#!/usr/bin/env bash
# Filo rutinleri. Eski Jarvis bülten ve 18:54 FX timer kapalı kalır.
set -euo pipefail
REMOTE_DIR="${REMOTE_DIR:-/home/${USER}/pi-gateway}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../lib/env-file.sh
source "${SCRIPT_DIR}/../lib/env-file.sh"
# shellcheck source=../lib/openbot-paths.sh
source "${SCRIPT_DIR}/../lib/openbot-paths.sh"
read_remote_dotenv || true

PY="${SCRIPT_DIR}/sync-fleet-routines.py"
DATA_ROOT="$(openbot_data_root)"
STATE_DIR="$(openbot_state_dir)"
export OPENBOT_DATA_ROOT="$DATA_ROOT" OPENBOT_STATE_DIR="$STATE_DIR"

log() { echo "[jarvis-routines] $*"; }

# Only the isolated infrastructure alert belongs to the gateway.
python3 "$PY" --check-alert || { log "Heimdall kontrolü başarısız; rutinler değiştirilmedi"; exit 1; }
