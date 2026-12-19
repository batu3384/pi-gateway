#!/usr/bin/env bash
# Docker restart loop algilama — health-check'ten bagimsiz, 5dk.
set -euo pipefail
REMOTE_DIR="${REMOTE_DIR:-/home/${USER}/pi-gateway}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../lib/env-file.sh
source "$SCRIPT_DIR/../lib/env-file.sh"
read_remote_dotenv || { echo "[container-watch] HATA: .env" >&2; exit 1; }
# shellcheck source=../lib/notify.sh
source "$SCRIPT_DIR/../lib/notify.sh"
if [[ -f "$SCRIPT_DIR/../lib/stack-health.sh" ]]; then
  # shellcheck source=../lib/stack-health.sh
  source "$SCRIPT_DIR/../lib/stack-health.sh"
fi

THRESHOLD="${CONTAINER_RESTART_ALERT_THRESHOLD:-3}"
REPEAT_SEC="${CONTAINER_RESTART_REPEAT_SEC:-21600}"
WINDOW_SEC="${CONTAINER_RESTART_WINDOW_SEC:-900}"
STABLE_SEC="${CONTAINER_RESTART_STABLE_SEC:-600}"
STATE="${CONTAINER_WATCH_STATE_PATH:-/var/lib/pi-gateway/container-watch-state.json}"
if [[ -n "${CONTAINER_WATCH_LIST:-}" ]]; then
  WATCH="${CONTAINER_WATCH_LIST}"
else
  _watch_list=(adguard unbound gateway-state glance)
  [[ "${ENABLE_CADDY:-true}" == "true" ]] && _watch_list+=(caddy)
  [[ "${ENABLE_GATUS:-true}" == "true" ]] && _watch_list+=(gatus)
  [[ "${ENABLE_MONITORING:-true}" == "true" ]] && _watch_list+=(victoriametrics node-exporter)
  [[ "${ENABLE_GRAFANA:-false}" == "true" ]] && _watch_list+=(grafana)
  [[ "${ENABLE_DOZZLE:-false}" == "true" ]] && _watch_list+=(dozzle docker-socket-proxy)
  [[ "${ENABLE_CROWDSEC:-true}" == "true" ]] && _watch_list+=(crowdsec)
  [[ "${ENABLE_NETALERTX:-false}" == "true" ]] && _watch_list+=(netalertx)
  WATCH="${_watch_list[*]}"
  unset _watch_list
fi

log() { echo "[container-watch] $*"; }

check_panels() {
  local name
  # Docker can report "running" while bind mounts still point to a detached SSD.
  local -a panels=(glance)
  [[ "${ENABLE_CADDY:-true}" == "true" ]] && panels+=(caddy)
  for name in gateway-state "${panels[@]}"; do
    timeout 6 docker exec "$name" cat /etc/resolv.conf /etc/hosts /etc/hostname >/dev/null 2>&1 \
      || { log "$name: Docker ağ dosyaları okunamadı"; return 1; }
  done
  for name in "${panels[@]}"; do
    if ! timeout 7 docker exec "$name" wget -T 4 -q -O- http://gateway-state/state.json 2>/dev/null |
      python3 -c 'import json, sys
raw = sys.stdin.buffer.read(65537)
if len(raw) > 65536:
    sys.exit(1)
try:
    data = json.loads(raw)
except (ValueError, RecursionError):
    sys.exit(1)
flag = data.get("storage_degraded") if isinstance(data, dict) else None
sys.exit(type(flag) is not int or flag not in (0, 1))'; then
      log "$name: gateway-state HTTP yanıtı doğrulanamadı"
      return 1
    fi
  done
}

if [[ "${1:-}" == "--check-panels" ]]; then
  check_panels
  exit 0
fi

if [[ "${1:-}" == "--self-check" ]]; then
  [[ "$THRESHOLD" =~ ^[0-9]+$ ]] || exit 1
  [[ "$WINDOW_SEC" =~ ^[0-9]+$ ]] || exit 1
  grep -q 'notify_container_restart' "$SCRIPT_DIR/../lib/notify.sh" || exit 1
  grep -q 'docker start' "$0" || exit 1
  grep -q 'docker-socket-proxy' "$0" || exit 1
  grep -E '^notify_enabled \|\| exit 0$' "$0" && exit 1
  grep -q 'rewrite_ok' "$0" || exit 1
  grep -q 'agh_force_stopped' "$0" || exit 1
  grep -q 'finally:' "$0" || exit 1
  grep -q 'docker_cli_ok' "$0" || exit 1
  python3 - "$THRESHOLD" "$WINDOW_SEC" <<'PY' || exit 1
import sys
threshold, window = int(sys.argv[1]), int(sys.argv[2])
now = 1_000_000.0
events = [{"at": now - 60, "delta": 1}, {"at": now - 120, "delta": 1}]
total = sum(e["delta"] for e in events if now - e["at"] < window)
assert total < threshold, "tek deploy spike alarm olmamali"
events.append({"at": now - 30, "delta": 2})
total = sum(e["delta"] for e in events if now - e["at"] < window)
assert total >= threshold, "gercek dongu alarm olmali"
PY
  log "self-check OK"
  exit 0
fi

if declare -F recover_service_running >/dev/null 2>&1 && recover_service_running; then
  log "stack recover suruyor — bu tick atlandi"
  exit 0
fi

_result="$(python3 - "$STATE" "$THRESHOLD" "$REPEAT_SEC" "$WINDOW_SEC" "$STABLE_SEC" "$WATCH" "$NOTIFY_STATE_DIR" <<'PY'
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

state_path, threshold_s, repeat_s, window_s, stable_s, watch_raw = sys.argv[1:7]
threshold = int(threshold_s)
repeat_sec = int(repeat_s)
window_sec = int(window_s)
stable_sec = int(stable_s)
watch = [w for w in watch_raw.split() if w]
now = datetime.now(timezone.utc).timestamp()

def load_state() -> dict:
    try:
        data = json.loads(Path(state_path).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}

def save_state(data: dict) -> None:
    path = Path(state_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    except PermissionError:
        subprocess.run(
            ["sudo", "tee", str(path)],
            input=json.dumps(data, indent=2) + "\n",
            text=True,
            check=True,
            stdout=subprocess.DEVNULL,
        )
        subprocess.run(["sudo", "chmod", "664", str(path)], check=False)

def docker_cli_ok() -> bool:
    try:
        subprocess.run(
            ["timeout", "8", "/usr/bin/docker", "info"],
            check=True,
            timeout=12,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return True
    except (subprocess.CalledProcessError, FileNotFoundError, subprocess.TimeoutExpired):
        return False


def inspect(name: str) -> tuple[int, str, bool]:
    fmt = "{{.RestartCount}}|{{.State.Status}}|{{.State.Running}}"
    try:
        out = subprocess.check_output(
            ["docker", "inspect", "-f", fmt, name],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=8,
        ).strip()
    except (subprocess.CalledProcessError, FileNotFoundError, subprocess.TimeoutExpired):
        return -1, "missing", False
    parts = out.split("|", 2)
    if len(parts) != 3:
        return -1, "unknown", False
    try:
        restarts = int(parts[0])
    except ValueError:
        restarts = -1
    return restarts, parts[1], parts[2] == "true"


def prune_events(events: list, cutoff: float) -> list[dict]:
    kept: list[dict] = []
    for raw in events:
        if not isinstance(raw, dict):
            continue
        try:
            at = float(raw.get("at", 0))
            delta = int(raw.get("delta", 0))
        except (TypeError, ValueError):
            continue
        if delta <= 0 or at < cutoff:
            continue
        kept.append({"at": at, "delta": delta})
    return kept


state = load_state()
alerts: list[tuple[str, int, str, int]] = []
recovered: list[str] = []
started: list[str] = []
degraded = Path(os.environ.get("STORAGE_DEGRADED_FLAG", "/run/pi-gateway/storage-degraded")).is_file()


def rewrite_ok() -> bool:
    ip = os.environ.get("PI_STATIC_IP", "127.0.0.1")
    domain = os.environ.get("LAN_DOMAIN", "home")
    try:
        out = subprocess.check_output(
            [
                "dig",
                "+tcp",
                "+time=1",
                "+tries=1",
                "+short",
                f"@{ip}",
                f"gateway.{domain}",
                "A",
            ],
            text=True,
            timeout=3,
            stderr=subprocess.DEVNULL,
        )
    except (subprocess.CalledProcessError, FileNotFoundError, subprocess.TimeoutExpired):
        return False
    return any(line.strip() == ip for line in out.splitlines())


def dns_fallback(*args: str) -> None:
    remote = os.environ.get("REMOTE_DIR", "")
    script = os.path.join(remote, "scripts/pi/dns-host-fallback.sh")
    if not os.path.isfile(script) or not args:
        return
    proc = subprocess.run(
        ["bash", script, *args],
        check=False,
        timeout=20,
        stdout=subprocess.DEVNULL,
    )
    if proc.returncode:
        print(f"WARN\tdns-fallback\t{proc.returncode}\t{' '.join(args)}", flush=True)


agh_force_stopped = False
if not docker_cli_ok():
    dns_fallback("start")
try:
    for name in watch:
        restarts, status, running = inspect(name)
        if restarts < 0:
            if name == "adguard":
                dns_fallback("start")
            continue
        allow_when_degraded = name in ("adguard", "unbound")
        # NetAlertX recovery belongs to health-check, which verifies SQLite before starting it.
        if name != "netalertx" and not running and status in ("exited", "created", "dead") and (not degraded or allow_when_degraded):
            if name == "adguard":
                if not docker_cli_ok():
                    dns_fallback("start")
                    continue
                dns_fallback("stop", "--force")
                agh_force_stopped = True
            try:
                subprocess.run(
                    ["docker", "start", name],
                    check=False,
                    timeout=8,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except (subprocess.TimeoutExpired, FileNotFoundError):
                pass
            restarts, status, running = inspect(name)
            if running:
                started.append(name)
            elif name == "adguard":
                dns_fallback("start")
                agh_force_stopped = False
            if restarts < 0:
                continue
        entry = state.get(name, {})
        if not isinstance(entry, dict):
            entry = {}

        last_seen = int(entry.get("last_seen_restarts", restarts))
        events = prune_events(entry.get("restart_events") or [], now - window_sec)
        if restarts > last_seen:
            events.append({"at": now, "delta": restarts - last_seen})

        window_total = sum(e["delta"] for e in events)
        restarting = status == "restarting"
        bad = restarting or window_total >= threshold
        # Reconcile with the durable outbox transition, including older missed closures.
        marker = Path(sys.argv[7]) / f"container-restart-{name}.state"
        announced = marker.is_file() and marker.read_text().strip() == "fail"
        was_alerting = bool(entry.get("alerting")) or announced
        last_alert = float(entry.get("last_alert_at") or 0)

        # Eski kümülatif alarm state — pencere sifirsa temizle
        if entry.get("last_alert_at") and not was_alerting and window_total == 0 and not restarting:
            entry.pop("last_alert_at", None)
            entry.pop("last_alert_restarts", None)

        if bad:
            should_alert = False
            if not announced:
                should_alert = True
            elif now - last_alert >= repeat_sec:
                should_alert = True
            if should_alert:
                alerts.append((name, window_total, status, restarts))
                entry["alerting"] = True
                entry["last_alert_at"] = now
                entry["last_alert_window_total"] = window_total
                entry.pop("stable_since", None)
        elif was_alerting and running and status == "running":
            stable_since = float(entry.get("stable_since") or 0)
            if not stable_since:
                entry["stable_since"] = now
            elif now - stable_since >= stable_sec:
                recovered.append(name)
                entry["alerting"] = False
                entry.pop("last_alert_at", None)
                entry.pop("last_alert_window_total", None)
        else:
            entry.pop("stable_since", None)

        entry["restart_events"] = events
        entry["last_seen_restarts"] = restarts
        entry["last_status"] = status
        entry["checked_at"] = datetime.now(timezone.utc).isoformat()
        state[name] = entry

    save_state(state)
    if agh_force_stopped:
        for _ in range(int(os.environ.get("AGH_REWRITE_WAIT_SEC", "45"))):
            if rewrite_ok():
                break
            time.sleep(1)
    dns_fallback("ensure")
    if rewrite_ok():
        agh_force_stopped = False
finally:
    if agh_force_stopped and not rewrite_ok():
        dns_fallback("start")

for name in started:
    print(f"START\t{name}")

for name, window_total, status, lifetime in alerts:
    print(f"ALERT\t{name}\t{window_total}\t{status}\t{lifetime}")

for name in recovered:
    print(f"OK\t{name}")
PY
)"
mapfile -t _lines <<<"$_result"

for line in "${_lines[@]:-}"; do
  IFS=$'\t' read -r kind arg1 arg2 arg3 arg4 <<<"$line"
  case "$kind" in
    START)
      log "durmus konteyner baslatildi: ${arg1}"
      ;;
    ALERT)
      log "uyari: ${arg1} window=${arg2} lifetime=${arg4:-?} status=${arg3}"
      notify_container_restart_warn "$arg1" "$arg2" "$arg3" "${arg4:-}" || true
      ;;
    OK)
      log "normale dondu: ${arg1}"
      notify_container_restart_ok "$arg1" || log "WARN: recovery pending: $arg1"
      ;;
    WARN)
      log "WARN: ${arg1} ${arg2:-} ${arg3:-}"
      ;;
  esac
done

if [[ "${ENABLE_CADDY:-true}" == true && ! -e "${STORAGE_DEGRADED_FLAG:-/run/pi-gateway/storage-degraded}" ]]; then
  if detail="$(check_panels)"; then
    notify_send_with_transition panel-io ok "Panel bağlantısı düzeldi" \
      "Docker ağ dosyaları ve iki panelin durum sorgusu doğrulandı." HTML || log "Panel bildirimi bekliyor"
  else
    log "$detail"
    notify_send_with_transition panel-io fail "Panel bağlantısı doğrulanamadı" \
      "$detail" HTML || log "Panel bildirimi bekliyor"
  fi
fi
