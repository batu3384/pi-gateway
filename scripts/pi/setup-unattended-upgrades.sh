#!/usr/bin/env bash
# Automatic Debian security updates + Docker live-restore.
# Docker engine packages are excluded: an engine upgrade restarts every container
# (DNS included) and stays a deliberate, manual action.
set -euo pipefail
export LC_ALL=C.UTF-8

log() { echo "[auto-updates] $*"; }
run_root() { if [[ "${EUID}" -eq 0 ]]; then "$@"; else sudo "$@"; fi; }

if ! grep -q 'install ok installed' < <(dpkg-query -W -f='${Status}' unattended-upgrades 2>/dev/null); then
  log "installing unattended-upgrades"
  run_root env DEBIAN_FRONTEND=noninteractive apt-get install -y -qq unattended-upgrades
fi

policy="$(mktemp)"
periodic="$(mktemp)"
trap 'rm -f "$policy" "$periodic"' EXIT
cat >"$policy" <<'CONF'
// Managed by pi-gateway (scripts/pi/setup-unattended-upgrades.sh) — do not edit.
// Security updates only; stable point releases stay a manual upgrade.
#clear Unattended-Upgrade::Origins-Pattern;
Unattended-Upgrade::Origins-Pattern {
        "origin=Debian,codename=${distro_codename}-security,label=Debian-Security";
};
Unattended-Upgrade::Package-Blacklist {
        "docker-ce";
        "docker-ce-cli";
        "docker-ce-rootless-extras";
        "containerd.io";
        "docker-buildx-plugin";
        "docker-compose-plugin";
};
Unattended-Upgrade::Automatic-Reboot "false";
Unattended-Upgrade::Remove-Unused-Kernel-Packages "true";
CONF
cat >"$periodic" <<'CONF'
// Managed by pi-gateway (scripts/pi/setup-unattended-upgrades.sh) — do not edit.
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
APT::Periodic::AutocleanInterval "7";
CONF
run_root install -o root -g root -m 644 "$policy" /etc/apt/apt.conf.d/52pi-gateway-unattended-upgrades
run_root install -o root -g root -m 644 "$periodic" /etc/apt/apt.conf.d/90pi-gateway-auto-upgrades
run_root systemctl enable --now apt-daily.timer apt-daily-upgrade.timer >/dev/null 2>&1 || true
log "unattended-upgrades: Debian-Security only, Docker engine excluded, no auto reboot"

# live-restore keeps containers (DNS) running while dockerd restarts or upgrades.
daemon_json=/etc/docker/daemon.json
if command -v docker >/dev/null 2>&1; then
  changed="$(run_root python3 - "$daemon_json" <<'PY'
import json, sys, tempfile, os
from pathlib import Path
path = Path(sys.argv[1])
cfg = {}
if path.exists() and path.read_text().strip():
    cfg = json.loads(path.read_text())
if cfg.get("live-restore") is True:
    print("0")
    raise SystemExit(0)
cfg["live-restore"] = True
path.parent.mkdir(parents=True, exist_ok=True)
fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".daemon.json.")
with os.fdopen(fd, "w") as fh:
    fh.write(json.dumps(cfg, indent=2) + "\n")
os.chmod(tmp, 0o644)
os.replace(tmp, path)
print("1")
PY
)"
  [[ "$changed" == "1" ]] && log "daemon.json: live-restore=true"
  live_restore() { timeout 10 docker info --format '{{.LiveRestoreEnabled}}' 2>/dev/null || true; }
  if [[ "$(live_restore)" != "true" ]]; then
    # SIGHUP reload: live-restore is a reloadable option, containers keep running.
    # systemd signals dockerd directly; docker.service's "kill -s HUP" ExecReload
    # fails under a Turkish LC_CTYPE (SIG/sig case folding).
    run_root systemctl kill --kill-whom=main --signal=SIGHUP docker.service
    for _ in 1 2 3 4 5; do
      [[ "$(live_restore)" == "true" ]] && break
      sleep 2
    done
    [[ "$(live_restore)" == "true" ]] || { log "ERROR: docker live-restore is not active"; exit 1; }
    log "docker live-restore enabled (SIGHUP reload, no container restart)"
  fi
fi
log "done"
