#!/usr/bin/env bash
# Delivers queued alerts (scripts/lib/notify-outbox.py) — pi-gateway-notify-outbox.timer.
set -euo pipefail
export LC_ALL=C.UTF-8
REMOTE_DIR="${REMOTE_DIR:-/home/${USER}/pi-gateway}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../lib/env-file.sh
source "$SCRIPT_DIR/../lib/env-file.sh"
read_remote_dotenv || { echo "[notify-outbox] ERROR: .env parse failed" >&2; exit 1; }
export OPENBOT_STATE_DIR JARVIS_AGENT_ID JARVIS_AGENT_NAME 2>/dev/null || true
exec python3 "$SCRIPT_DIR/../lib/notify-outbox.py" "${1:-flush}"
