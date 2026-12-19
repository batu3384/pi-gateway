#!/usr/bin/env bash
# Push SLO heartbeats to Gatus external endpoints (health timer)
# Gatus v5.4+: POST /api/v1/endpoints/{group}_{name}/external?success=bool
#              Authorization: Bearer <token>
set -euo pipefail
# shellcheck source=../lib/env-file.sh
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/../lib/env-file.sh"
read_remote_dotenv || exit 0
[[ "${ENABLE_GATUS:-true}" == "true" ]] || exit 0
STATE_JSON="${PI_GATEWAY_STATE_JSON:-/var/lib/pi-gateway/state.json}"
[[ -f "$STATE_JSON" ]] || exit 0
GATUS_URL="${GATUS_URL:-http://127.0.0.1:${GATUS_PORT:-3001}}"

export STATE_JSON
export OFFSITE_BACKUP_MAX_AGE_DAYS="${OFFSITE_BACKUP_MAX_AGE_DAYS:-7}"
export BACKUP_DRILL_MAX_AGE_DAYS="${BACKUP_DRILL_MAX_AGE_DAYS:-30}"
export GATUS_URL

python3 <<'PY'
import json, os, sys, time, urllib.parse, urllib.request
from datetime import datetime
from pathlib import Path

state = json.loads(Path(os.environ["STATE_JSON"]).read_text(encoding="utf-8"))
stamp = datetime.fromisoformat(state["ts"].replace("Z", "+00:00"))
if not stamp.tzinfo or not 0 <= time.time() - stamp.timestamp() <= 720:
    sys.exit("Cannot publish a heartbeat from stale gateway state")
offsite_max = int(os.environ.get("OFFSITE_BACKUP_MAX_AGE_DAYS", "7") or 0)
drill_max = int(os.environ.get("BACKUP_DRILL_MAX_AGE_DAYS", "30") or 0)
base = os.environ.get("GATUS_URL", "http://127.0.0.1:3001").rstrip("/")
failures = []

NAME_MAP = {
    "GATUS_PUSH_TOKEN_STORAGE": "slo_slo-storage",
    "GATUS_PUSH_TOKEN_OFFSITE": "slo_slo-offsite-backup",
    "GATUS_PUSH_TOKEN_DRILL": "slo_slo-restore-drill",
}

def push(env_key: str, ok: bool, msg: str) -> None:
    token = os.environ.get(env_key, "").strip()
    key = NAME_MAP.get(env_key)
    if not token or not key:
        return
    url = f"{base}/api/v1/endpoints/{key}/external"
    params = {"success": "true" if ok else "false"}
    if not ok and msg:
        params["error"] = msg
    url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, method="POST", headers={"Authorization": f"Bearer {token}"})
    try:
        urllib.request.urlopen(req, timeout=10).read()
    except Exception as exc:
        print(f"[slo-heartbeat] FAIL {env_key}: {type(exc).__name__}", file=sys.stderr)
        failures.append(env_key)

if state.get("storage_degraded") == 1 or state.get("ssd_mount_healthy") != 1:
    push("GATUS_PUSH_TOKEN_STORAGE", False, "storage degraded or ssd unhealthy")
else:
    push("GATUS_PUSH_TOKEN_STORAGE", True, "storage ok")

age = int(state.get("offsite_backup_age_days", -1))
if offsite_max > 0 and (age < 0 or age > offsite_max):
    push("GATUS_PUSH_TOKEN_OFFSITE", False, f"offsite age {age}d")
else:
    push("GATUS_PUSH_TOKEN_OFFSITE", True, f"offsite age {age}d")

dage = int(state.get("backup_restore_drill_age_days", -1))
drill_failed = int(state.get("backup_restore_drill_failed", 0) or 0)
if drill_failed == 1 or (drill_max > 0 and (dage < 0 or dage > drill_max)):
    push("GATUS_PUSH_TOKEN_DRILL", False, f"drill failed={drill_failed} age={dage}d")
else:
    push("GATUS_PUSH_TOKEN_DRILL", True, f"drill age {dage}d")

# Optional independent dead-man's-switch heartbeat (e.g., Healthchecks.io / Uptime Kuma)
# Sends zero payload/PII only when core DNS + storage are healthy so Pi power-off alerts externally.
ext_url = os.environ.get("EXTERNAL_HEARTBEAT_URL", "").strip()
if ext_url.startswith("https://"):
    core_ok = (
        state.get("storage_degraded") == 0
        and state.get("ssd_mount_healthy") == 1
        and int(state.get("dns_latency_ms", -1)) >= 0
    )
    if core_ok:
        req = urllib.request.Request(ext_url, method="GET", headers={"User-Agent": "pi-gateway-heartbeat"})
        try:
            urllib.request.urlopen(req, timeout=5).read(64)
        except Exception as exc:
            print(f"[slo-heartbeat] WARN external heartbeat failed: {type(exc).__name__}", file=sys.stderr)

if failures:
    raise SystemExit(f"heartbeat push failed: {', '.join(sorted(set(failures)))}")
PY
