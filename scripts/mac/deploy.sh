#!/usr/bin/env bash
# Pi Gateway deploy
#
# DEPLOY_MODE=full (default) — validate → rsync → bootstrap → compose → post-deploy → smoke
# DEPLOY_MODE=code           — validate → rsync → post-deploy-code (privileged + OpenBot/notify)
#   make deploy-code — rollback to the previous release: make rollback
#
# Full without image pull: DEPLOY_SKIP_PULL=true make deploy
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../lib/common.sh
source "$SCRIPT_DIR/../lib/common.sh"
load_env
PI_USER="${PI_USER:-pi}"
PI_HOST="${PI_HOST:-}"
REMOTE_DIR="${REMOTE_DIR:-/home/$PI_USER/pi-gateway}"
STORAGE_TYPE="${STORAGE_TYPE:-hybrid}"
PI_DEPLOY_HOST="${PI_DEPLOY_HOST:-}"
SSH_HOST="${PI_DEPLOY_HOST:-$(deploy_host)}"
DEPLOY_MODE="${DEPLOY_MODE:-full}"
export PI_DEPLOY_HOST
[[ -n "$SSH_HOST" ]] || die "PI_DEPLOY_HOST, PI_STATIC_IP or PI_HOST required"
case "$DEPLOY_MODE" in
  full|code) ;;
  *) die "DEPLOY_MODE=$DEPLOY_MODE — full|code" ;;
esac

# Deploys must be reproducible: the Pi records the commit it runs.
if [[ -n "$(git -C "$PROJECT_DIR" status --porcelain 2>/dev/null)" && "${ALLOW_DIRTY_DEPLOY:-0}" != "1" ]]; then
  die "Uncommitted changes in the working tree — commit them or set ALLOW_DIRTY_DEPLOY=1"
fi
DEPLOY_VERSION="$(git -C "$PROJECT_DIR" describe --always --dirty --tags 2>/dev/null || echo unknown)"
[[ "$DEPLOY_VERSION" =~ ^[A-Za-z0-9._-]+$ ]] || die "Invalid release identifier"

"$SCRIPT_DIR/ensure-secrets.sh"
"$SCRIPT_DIR/render-config.sh"
"$SCRIPT_DIR/validate.sh"
"$SCRIPT_DIR/pre-deploy-check.sh"
# shellcheck source=../lib/compose-profiles.sh
source "$SCRIPT_DIR/../lib/compose-profiles.sh"
load_compose_profiles
# shellcheck disable=SC2154
PROFILES=("${profiles[@]}")

SSH_OPTS=(-o ConnectTimeout=15 -o BatchMode=yes -o ServerAliveInterval=15 -o ServerAliveCountMax=3)
log "Deploy mode=$DEPLOY_MODE -> $PI_USER@$SSH_HOST:$REMOTE_DIR"
ssh "${SSH_OPTS[@]}" "$PI_USER@$SSH_HOST" "mkdir -p '$REMOTE_DIR'"
ssh "${SSH_OPTS[@]}" "$PI_USER@$SSH_HOST" \
  "test -d /var/lib/pi-gateway || sudo -n install -d -m 755 -o '$PI_USER' /var/lib/pi-gateway"
release_tree="$(mktemp -d)"
remote_filter="$REMOTE_DIR/.deploy-tmp.filter.$$"
cleanup() {
  rm -rf -- "$release_tree"
  if [[ -n "$remote_filter" ]]; then
    ssh "${SSH_OPTS[@]}" "$PI_USER@$SSH_HOST" "rm -f -- '$remote_filter'" \
      || log "WARN: could not remove this deploy's temporary filter"
  fi
}
trap cleanup EXIT
# Use the new filter even on the first deployment from an older release.
ssh "${SSH_OPTS[@]}" "$PI_USER@$SSH_HOST" "umask 077; cat > '$remote_filter'" \
  < "$PROJECT_DIR/scripts/lib/deploy-rsync.filter"
ssh "${SSH_OPTS[@]}" "$PI_USER@$SSH_HOST" \
  "if test -f '$REMOTE_DIR/compose/docker-compose.yml'; then REMOTE_DIR='$REMOTE_DIR' PI_GATEWAY_RELEASE_FILTER='$remote_filter' bash -s snapshot; fi" \
  < "$PROJECT_DIR/scripts/pi/deploy-release.sh" || die "Release snapshot failed; deployment aborted"
# Do not promote ignored files, credentials, or untracked local artifacts.
git -C "$PROJECT_DIR" ls-files -z | rsync -a --from0 --files-from=- "$PROJECT_DIR/" "$release_tree/"
record_release() {
  local marker="$1"
  ssh "${SSH_OPTS[@]}" "$PI_USER@$SSH_HOST" \
    "set -e; d=/var/lib/pi-gateway; mkdir -p \"\$d\"; p=\$(mktemp \"\$d/.${marker}.XXXXXX\"); printf '%s %s %s\\n' '$DEPLOY_VERSION' '$(date -u +%FT%TZ)' '$DEPLOY_MODE' >\"\$p\"; chmod 644 \"\$p\"; mv -f -- \"\$p\" \"\$d/$marker\""
}
record_release deploy-attempted
rsync -avz --delay-updates --delete-delay --chmod=go-w \
  -e "ssh -o ConnectTimeout=15 -o BatchMode=yes -o ServerAliveInterval=15 -o ServerAliveCountMax=3" \
  --filter="merge $PROJECT_DIR/scripts/lib/deploy-rsync.filter" \
  "$release_tree/" "$PI_USER@$SSH_HOST:$REMOTE_DIR/"
ssh "${SSH_OPTS[@]}" "$PI_USER@$SSH_HOST" "rm -f -- '$remote_filter'"
remote_filter=""
DEPLOY_STAGE="${REMOTE_DIR}/.deploy-tmp.$$"
ssh "${SSH_OPTS[@]}" "$PI_USER@$SSH_HOST" "install -d -m 700 '$DEPLOY_STAGE'"
if ! scp "${SSH_OPTS[@]}" "$PROJECT_DIR/.env" "$PI_USER@$SSH_HOST:${DEPLOY_STAGE}/pi-gateway.env.new"; then
  ssh "${SSH_OPTS[@]}" "$PI_USER@$SSH_HOST" "rm -rf '$DEPLOY_STAGE'" 2>/dev/null || true
  die ".env scp basarisiz"
fi
ssh "${SSH_OPTS[@]}" "$PI_USER@$SSH_HOST" "REMOTE_DIR='$REMOTE_DIR' DEPLOY_STAGE='$DEPLOY_STAGE' bash -s" <<'ENVMERGE'
set -euo pipefail
umask 077
R="${REMOTE_DIR}"
STAGE="${DEPLOY_STAGE}"
trap 'rm -rf "$STAGE"' EXIT
NEW="${STAGE}/pi-gateway.env.new"
OLD="${R}/.env"
OUT="${R}/.env"
PRESERVE='CROWDSEC_BOUNCER_KEY CROWDSEC_API_KEY OPENBOT_JARVIS_AUTOMATION NOTIFY_BACKEND OPENBOT_ALERT_MODE OPENBOT_JARVIS OPENBOT_NATIVE OPENBOT_DATA_ROOT OPENBOT_STATE_DIR OPENBOT_USER OPENBOT_SERVER_NAME JARVIS_AGENT_ID NETALERTX_GID'
python3 - "$NEW" "$OLD" "$OUT" $PRESERVE <<'PY'
import os
import sys
import tempfile
from pathlib import Path
new_path, old_path, out_path = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
preserve = set(sys.argv[4:])
def parse(path: Path) -> dict[str, str]:
    data = {}
    if not path.is_file():
        return data
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line or line.lstrip().startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        data[k.strip()] = v
    return data
new = parse(new_path)
old = parse(old_path)
for k in preserve:
    ov = old.get(k, "").strip()
    nv = new.get(k, "").strip()
    if ov and (not nv or nv.startswith("CHANGE_ME") or nv.startswith("Degistir")):
        new[k] = old[k]
lines = new_path.read_text(encoding="utf-8").splitlines() if new_path.is_file() else []
out_lines = []
seen = set()
for line in lines:
    if line and not line.lstrip().startswith("#") and "=" in line:
        k = line.partition("=")[0].strip()
        seen.add(k)
        if k in new:
            out_lines.append(f"{k}={new[k]}")
            continue
    out_lines.append(line)
for k in sorted(preserve):
    if k in new and k not in seen:
        out_lines.append(f"{k}={new[k]}")
fd, tmp_name = tempfile.mkstemp(prefix=".env.tmp.", dir=str(out_path.parent))
try:
    os.fchmod(fd, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write("\n".join(out_lines) + "\n")
    os.replace(tmp_name, out_path)
except Exception:
    try:
        os.unlink(tmp_name)
    except OSError:
        pass
    raise
print(f"[env-merge] preserved={','.join(sorted(preserve & set(old))) or 'none'}")
PY
chmod 600 "$OUT"
ENVMERGE
SYNC_SKIP_ENV=true SYNC_DHCPCD="$DEPLOY_MODE" "$SCRIPT_DIR/sync-rendered-configs.sh" \
  || die "Rendered config sync basarisiz"

DEPLOY_HOST="${PI_DEPLOY_HOST:-$(deploy_host)}"

finish_urls() {
  local proto="https"
  [[ "${ENABLE_TLS:-true}" == "true" ]] || proto="http"
  DOMAIN="${LAN_DOMAIN:-home}"
  log "Deploy complete (mode=$DEPLOY_MODE)"
  log "  Gateway : ${proto}://gateway.${DOMAIN}"
  [[ "${ENABLE_GATUS:-true}" == "true" ]] && log "  Status  : ${proto}://status.${DOMAIN}"
  [[ "${ENABLE_GRAFANA:-false}" == "true" ]] && log "  Grafana : ${proto}://grafana.${DOMAIN}"
  [[ "${ENABLE_DOZZLE:-false}" == "true" ]] && log "  Logs    : ${proto}://logs.${DOMAIN}"
  log "  DNS     : ${proto}://dns.${DOMAIN}"
  log "  UFW     : ${UFW_ADMIN_EXPOSURE:-caddy-only}"
  if [[ "${NETWORK_MODE:-router-dns}" == "router-dns" ]]; then
    log "  ACTION  : Router DNS -> ${PI_STATIC_IP:-$PI_HOST}"
  else
    log "  ACTION  : Router DHCP OFF; AdGuard DHCP active"
  fi
}

# --- code path: no bootstrap / canary / full post-deploy ---
if [[ "$DEPLOY_MODE" == "code" ]]; then
  log "Code path: privileged + OpenBot/notify (bootstrap/canary/UFW skip)"
  ssh -tt -o ConnectTimeout=20 "$PI_USER@$DEPLOY_HOST" \
    "chmod +x '$REMOTE_DIR/scripts/pi/post-deploy-code.sh' && REMOTE_DIR='$REMOTE_DIR' bash '$REMOTE_DIR/scripts/pi/post-deploy-code.sh'"
  ssh "$PI_USER@$DEPLOY_HOST" "REMOTE_DIR='$REMOTE_DIR' bash '$REMOTE_DIR/scripts/pi/smoke-test.sh'"
  record_release deployed-version
  finish_urls
  exit 0
fi

# --- full path ---
ssh -tt "$PI_USER@$SSH_HOST" "REMOTE_DIR='$REMOTE_DIR' bash '$REMOTE_DIR/scripts/pi/bootstrap.sh'"
wait_ssh() {
  local host="$1" tries="${2:-24}" i
  for ((i = 1; i <= tries; i++)); do
    if ssh -o ConnectTimeout=5 -o BatchMode=yes -o StrictHostKeyChecking=accept-new \
      "$PI_USER@$host" 'true' 2>/dev/null; then
      log "SSH ready: $PI_USER@$host (attempt $i)"
      return 0
    fi
    sleep 5
  done
  die "SSH failed after dhcpcd/bootstrap: $PI_USER@$host — need working SSH key (ssh-copy-id); password-only auth not supported for deploy"
}
log "Waiting for SSH on deploy host ($DEPLOY_HOST) after bootstrap..."
wait_ssh "$DEPLOY_HOST"
PROFILE_ARGS="${PROFILES[*]}"
COMPOSE_MODE="$(ssh -o ConnectTimeout=20 "$PI_USER@$DEPLOY_HOST" \
  "REMOTE_DIR='$REMOTE_DIR' bash -s" <<'REMOTE_EOF'
set -euo pipefail
source "$REMOTE_DIR/scripts/lib/env-file.sh"
read_remote_dotenv || exit 1
source "$REMOTE_DIR/scripts/lib/stack-health.sh"
if ! needs_ssd_storage; then
  echo full
  exit 0
fi
if storage_degraded || ! ssd_mount_healthy; then
  echo core-dns
else
  echo full
fi
REMOTE_EOF
)" || die "SSH compose mode probe failed: $PI_USER@$DEPLOY_HOST"
COMPOSE_MODE="$(echo "$COMPOSE_MODE" | tr -d '\r' | tail -1)"
case "$COMPOSE_MODE" in
  full|core-dns) ;;
  *)
    log "WARN: COMPOSE_MODE='$COMPOSE_MODE' gecersiz — core-dns"
    COMPOSE_MODE="core-dns"
    ;;
esac
if [[ "$COMPOSE_MODE" == "core-dns" ]]; then
  log "SSD yok/degraded — compose core-dns (unbound+adguard; caddy opsiyonel)"
  core_pull=(unbound adguard)
  [[ "${ENABLE_CADDY:-true}" == "true" ]] && core_pull+=(glance caddy)
  if [[ "${DEPLOY_SKIP_PULL:-false}" != "true" ]]; then
    ssh -o ConnectTimeout=20 "$PI_USER@$DEPLOY_HOST" \
      "cd '$REMOTE_DIR/compose' && docker compose --env-file ../.env --profile caddy pull ${core_pull[*]}" \
      || log "WARN: core-dns pull kismi"
  fi
  ssh -o ConnectTimeout=20 "$PI_USER@$DEPLOY_HOST" \
    "REMOTE_DIR='$REMOTE_DIR' COMPOSE_RECOVER_MODE=core-dns bash '$REMOTE_DIR/scripts/pi/recover-compose-up.sh'"
else
  if [[ "${ENABLE_CANARY_COMPOSE_UPDATE:-true}" == "true" ]]; then
    if [[ "${DEPLOY_SKIP_PULL:-false}" == "true" ]]; then
      log "canary compose up (pull skipped — DEPLOY_SKIP_PULL=true)"
      ssh -o ConnectTimeout=20 "$PI_USER@$DEPLOY_HOST" \
        "REMOTE_DIR='$REMOTE_DIR' DEPLOY_SKIP_PULL=true bash '$REMOTE_DIR/scripts/pi/canary-compose-update.sh'"
    else
      log "canary compose update (DNS -> edge -> rest)"
      ssh -o ConnectTimeout=20 "$PI_USER@$DEPLOY_HOST" \
        "REMOTE_DIR='$REMOTE_DIR' bash '$REMOTE_DIR/scripts/pi/canary-compose-update.sh'"
    fi
  elif [[ "${DEPLOY_SKIP_PULL:-false}" == "true" ]]; then
    ssh -o ConnectTimeout=20 "$PI_USER@$DEPLOY_HOST" "cd '$REMOTE_DIR/compose' && docker compose --env-file ../.env $PROFILE_ARGS up -d --remove-orphans && docker compose --env-file ../.env $PROFILE_ARGS up -d --force-recreate unbound"
  else
    ssh -o ConnectTimeout=20 "$PI_USER@$DEPLOY_HOST" "cd '$REMOTE_DIR/compose' && docker compose --env-file ../.env $PROFILE_ARGS pull && docker compose --env-file ../.env $PROFILE_ARGS up -d --remove-orphans && docker compose --env-file ../.env $PROFILE_ARGS up -d --force-recreate unbound"
  fi
fi

# Sabit sleep yerine DNS settle (erken cikis)
SETTLE="${DEPLOY_POST_COMPOSE_WAIT_SEC:-12}"
if (( SETTLE > 0 )); then
  log "Compose settle (max ${SETTLE}s, DNS hazirsa erken)..."
  ssh -o ConnectTimeout=20 "$PI_USER@$DEPLOY_HOST" \
    "REMOTE_DIR='$REMOTE_DIR' SETTLE='$SETTLE' bash -s" <<'SETTLE_EOF'
set -euo pipefail
max="${SETTLE:-12}"
ip="${PI_STATIC_IP:-127.0.0.1}"
# shellcheck source=/dev/null
source "$REMOTE_DIR/scripts/lib/env-file.sh" 2>/dev/null || true
read_remote_dotenv 2>/dev/null || true
ip="${PI_STATIC_IP:-$ip}"
end=$((SECONDS + max))
while (( SECONDS < end )); do
  if command -v dig >/dev/null 2>&1 \
    && dig +time=1 +tries=1 "@${ip}" cloudflare.com A +short 2>/dev/null | grep -qE '^[0-9.]+$'; then
    echo "[settle] DNS OK (${SECONDS}s)"
    exit 0
  fi
  sleep 2
done
echo "[settle] timeout ${max}s — devam"
SETTLE_EOF
fi

ssh -tt "$PI_USER@$DEPLOY_HOST" "REMOTE_DIR='$REMOTE_DIR' bash '$REMOTE_DIR/scripts/pi/post-deploy.sh'"
ssh "$PI_USER@$DEPLOY_HOST" "REMOTE_DIR='$REMOTE_DIR' bash '$REMOTE_DIR/scripts/pi/smoke-test.sh'"
record_release deployed-version
finish_urls
