#!/usr/bin/env bash
# Root systemd unit'lerinin calistiracagi scriptleri root-owned lib'e kopyalar.
set -euo pipefail

if [[ -z "${REMOTE_DIR:-}" ]]; then
  _priv_user="${SUDO_USER:-${USER:-}}"
  if [[ -z "$_priv_user" || "$_priv_user" == "root" ]]; then
    echo "[install-priv] HATA: REMOTE_DIR yok (sudo ortamı root'a düştü)" >&2
    exit 1
  fi
  REMOTE_DIR="/home/${_priv_user}/pi-gateway"
fi
LIB_DIR="${PI_GATEWAY_LIB_DIR:-/usr/local/lib/pi-gateway}"

log() { echo "[install-priv] $*"; }

SCRIPTS=(
  scripts/pi/recover-readonly-root.sh
  scripts/pi/recover-stack.sh
  scripts/pi/recover-compose-up.sh
  scripts/pi/ensure-ssd-fstab.sh
  scripts/pi/ensure-data-symlink.sh
  scripts/pi/apply-adguard-rewrites.sh
  scripts/pi/apply-adguard-filters.sh
  scripts/pi/apply-adguard-dns.sh
  scripts/pi/configure-adguard.sh
  scripts/pi/diagnose-dns-bypass.sh
  scripts/pi/ensure-adguard-blocking.sh
  scripts/pi/health-check.sh
  scripts/pi/check-sd-health.sh
  scripts/pi/setup-docker-fallback.sh
  scripts/pi/setup-docker-ssd.sh
  scripts/pi/ssd-hotplug-handler.sh
  scripts/pi/setup-ssd-data.sh
  scripts/lib/stack-health.sh
  scripts/lib/env-file.sh
  scripts/lib/unified-login.sh
  scripts/lib/modem_inventory.py
  scripts/lib/ufw-reconcile.py
  scripts/lib/ssd-alive.sh
  scripts/lib/ssd-usb-metrics.py
  scripts/lib/zte-h3600p.py
  scripts/lib/compose-profiles.sh
  scripts/lib/images.sh
  scripts/pi/export-gateway-state.sh
  scripts/pi/export-adguard-metrics.sh
  scripts/pi/push-slo-heartbeat.sh
  scripts/pi/repair-docker-network-store.sh
  scripts/pi/repair-post-ssd-recovery.sh
  scripts/pi/repair-adguard-bbolt.sh
  scripts/pi/setup-firewall.sh
  scripts/pi/setup-dozzle.sh
  scripts/pi/fix-config-perms.sh
  scripts/pi/ensure-netalert-db-access.sh
  scripts/pi/wait-adguard-dns.sh
  scripts/pi/sync-modem-inventory.sh
  scripts/lib/adguard-metrics.py
  scripts/lib/sync-adguard-clients.py
  scripts/lib/adguard-filters.py
  scripts/lib/unbound-dnssec.sh
  scripts/lib/gateway-probes.py
  scripts/lib/network_intel.py
  scripts/lib/log_digest.py
  scripts/lib/netalert-devices.py
  scripts/lib/netalert_inventory.py
  scripts/lib/notify.sh
  scripts/lib/openbot-notify.sh
  scripts/lib/notify-outbox.py
  scripts/pi/notify-outbox-flush.sh
  scripts/pi/sync-ipv6-dns-firewall.sh
  scripts/lib/openbot-paths.sh
  scripts/lib/reset-gateway-units.sh
  scripts/pi/boot-notify.sh
  scripts/pi/jarvis-send.sh
  scripts/pi/jarvis-snapshot.sh
  scripts/pi/jarvis-health-brief.sh
  scripts/pi/gateway-status.sh
  scripts/pi/ops-report.sh
  scripts/pi/restart-monitoring-stack.sh
  scripts/lib/ops-broker.py
  scripts/pi/pi-gateway-ops
  scripts/pi/fleet-shared-rotate.sh
  scripts/pi/pi-fleet-maintenance.sh
  scripts/pi/render-ultron-pdf.sh
  scripts/pi/sync-fleet-routines.py
  scripts/pi/pi-fleet-watchdog.sh
  scripts/pi/verify-openbot-fleet.sh
  scripts/pi/heal-openbot-fleet.sh
  scripts/pi/repair-openbot-provider-runtimes.sh
  scripts/lib/patch-openbot-asar.py
  scripts/lib/openbot-renderer-guard.py
  scripts/lib/openbot-metrics.py
  scripts/lib/personal-ops.py
  scripts/lib/routine-check.py
  scripts/pi/tune-hermes-memory.sh
  scripts/pi/apply-openbot-devin-stall.sh
  scripts/lib/reap-dead-docker-scopes.sh
  scripts/lib/adguard-api.sh
  scripts/lib/dns-dot-proxy.py
  scripts/pi/dns-host-fallback.sh
  scripts/lib/ensure-data-symlink.sh
  scripts/lib/containerd-root.sh
  scripts/lib/crowdsec-journal-feed.py
  scripts/lib/panel-links.py
  scripts/pi/ssd-fsck.sh
  scripts/pi/ssd-health.sh
  scripts/pi/prune-sd-space.sh
  scripts/pi/setup-tailscale-panel-ports.sh
  scripts/pi/sync-crowdsec-ufw.sh
  scripts/pi/backup.sh
  scripts/pi/restic-backup.sh
  scripts/lib/recovery-sqlite.py
  scripts/pi/restic-repair.sh
  scripts/pi/restic-offsite-copy.sh
  scripts/pi/notify-failure.sh
  scripts/pi/quake-alert.sh
  scripts/lib/quake-alert.py
  scripts/lib/dhcp-dns-offer.sh
  scripts/pi/setup-openbot-zai-jarvis.sh
)

run_root() {
  if [[ "${EUID}" -eq 0 ]]; then
    "$@"
  else
    sudo "$@"
  fi
}

run_root mkdir -p "$LIB_DIR/scripts/pi" "$LIB_DIR/scripts/lib" /run/pi-gateway /run/pi-gateway/crowdsec-logs /usr/local/sbin
_pi_state_user="${SUDO_USER:-${USER:-pi}}"
if [[ "$_pi_state_user" == "root" && "$REMOTE_DIR" =~ /home/([^/]+)/ ]]; then
  _pi_state_user="${BASH_REMATCH[1]}"
fi
run_root chown "${_pi_state_user}:${_pi_state_user}" /run/pi-gateway
run_root chmod 775 /run/pi-gateway
run_root chmod 755 /run/pi-gateway/crowdsec-logs
if [[ -f "${REMOTE_DIR}/host/tmpfiles.d/pi-gateway.conf" ]]; then
  _tmpf="$(mktemp)"
  sed "s|PI_USER|${_pi_state_user}|g" "${REMOTE_DIR}/host/tmpfiles.d/pi-gateway.conf" >"$_tmpf"
  run_root install -o root -g root -m 644 "$_tmpf" /etc/tmpfiles.d/pi-gateway.conf
  rm -f "$_tmpf"
  run_root systemd-tmpfiles --create /etc/tmpfiles.d/pi-gateway.conf 2>/dev/null || true
fi
run_root mkdir -p /var/lib/pi-gateway /var/lib/pi-gateway/metrics /var/lib/pi-gateway/public
run_root chown "${_pi_state_user}:${_pi_state_user}" \
  /var/lib/pi-gateway /var/lib/pi-gateway/metrics /var/lib/pi-gateway/public
run_root chmod 775 /var/lib/pi-gateway /var/lib/pi-gateway/metrics
run_root chmod 755 /var/lib/pi-gateway/public
if [[ ! -f /var/lib/pi-gateway/public/state.json ]]; then
  _pub_tmp="$(mktemp)"
  if [[ -f /var/lib/pi-gateway/state.json && ! -L /var/lib/pi-gateway/state.json ]]; then
    cp /var/lib/pi-gateway/state.json "$_pub_tmp"
  else
    printf '{"ts":"","ssd_mount_healthy":1,"storage_degraded":0}\n' >"$_pub_tmp"
  fi
  run_root install -o "$_pi_state_user" -g "$_pi_state_user" -m 644 \
    "$_pub_tmp" /var/lib/pi-gateway/public/state.json
  rm -f "$_pub_tmp"
fi

install_verified() {
  local src="$1" dst="$2" before after
  [[ -f "$src" ]] || {
    log "HATA: privileged kaynak yok — $src"
    exit 1
  }
  [[ -z "$(find "$src" -maxdepth 0 -perm /022 2>/dev/null)" ]] || {
    log "HATA: group/world-writable kaynak reddedildi — $src"
    exit 1
  }
  before="$(sha256sum "$src" | awk '{print $1}')"
  [[ -n "$before" ]] || {
    log "HATA: kaynak hash alinamadi — $src"
    exit 1
  }
  run_root install -o root -g root -m 755 -D "$src" "$dst"
  after="$(run_root sha256sum "$dst" | awk '{print $1}')"
  [[ "$after" == "$before" ]] || {
    log "HATA: install hash uyusmazligi — $src"
    exit 1
  }
  [[ "$(sha256sum "$src" | awk '{print $1}')" == "$before" ]] || {
    log "HATA: kaynak install sirasinda degisti — $src"
    exit 1
  }
}

for rel in "${SCRIPTS[@]}"; do
  src="${REMOTE_DIR}/${rel}"
  dst="${LIB_DIR}/${rel}"
  install_verified "$src" "$dst"
done

# Yetim/emekli privileged script'leri temizle (drift & stale root kod kalmasin)
declare -A _expected_priv=()
for rel in "${SCRIPTS[@]}"; do
  _expected_priv["${LIB_DIR}/${rel}"]=1
done
for _sub in scripts/pi scripts/lib; do
  if [[ -d "${LIB_DIR}/${_sub}" ]]; then
    while IFS= read -r -d '' _f; do
      if [[ -z "${_expected_priv[$_f]+x}" ]]; then
        run_root rm -f "$_f"
        log "Yetim privileged dosya silindi: ${_f#"${LIB_DIR}/"}"
      fi
    done < <(find "${LIB_DIR}/${_sub}" -maxdepth 1 -type f -print0 2>/dev/null)
  fi
done
unset _expected_priv _sub _f

ssd_src="${REMOTE_DIR}/scripts/pi/setup-ssd-data.sh"
if [[ -f "$ssd_src" ]]; then
  run_root install -o root -g root -m 755 -D \
    "$LIB_DIR/scripts/pi/setup-ssd-data.sh" /usr/local/sbin/pi-setup-ssd-data.sh
  log "OK /usr/local/sbin/pi-setup-ssd-data.sh"
fi

# Deploy drift kontrolu + install sonrasi hash (systemd path integrity)
if command -v sha256sum >/dev/null 2>&1; then
  tmp_sha="$(mktemp)"
  (cd "$REMOTE_DIR" && sha256sum "${SCRIPTS[@]}") >"$tmp_sha"
  run_root install -o root -g root -m 644 "$tmp_sha" "$LIB_DIR/.scripts-sha256"
  rm -f "$tmp_sha"
  tmp_inst="$(mktemp)"
  (
    cd "$LIB_DIR" || exit 0
    sha256sum "${SCRIPTS[@]}" 2>/dev/null
  ) >"$tmp_inst"
  run_root install -o root -g root -m 644 "$tmp_inst" "$LIB_DIR/.installed-sha256"
  rm -f "$tmp_inst"
fi

log "OK root-owned lib: $LIB_DIR"

# shellcheck source=../lib/systemd-units.sh
source "${REMOTE_DIR}/scripts/lib/systemd-units.sh"
install_unit() {
  pg_install_unit "$1" "$REMOTE_DIR" || { log "HATA: unit kurulamadi — $1"; exit 1; }
}

for unit in \
  pi-cpufreq.service \
  pi-fleet-watchdog.service pi-fleet-watchdog.timer \
  pi-fleet-maintenance.service pi-fleet-maintenance.timer \
  pi-personal-reminders.service pi-personal-reminders.timer \
  pi-gateway-health.service pi-gateway-health.timer \
  pi-gateway-health-failure.service \
  pi-gateway-notify-outbox.service pi-gateway-notify-outbox.timer \
  pi-gateway-ops.socket pi-gateway-ops@.service \
  pi-gateway-dns6-firewall.service pi-gateway-dns6-firewall.timer \
  pi-gateway-boot-notify.service \
  pi-gateway-backup.service pi-gateway-backup.timer \
  pi-gateway-adguard-config.service \
  pi-gateway-adguard-filters.service pi-gateway-adguard-filters.timer \
  pi-gateway-adguard-filters-failure.service \
  pi-gateway-crowdsec-ufw.service pi-gateway-crowdsec-ufw.timer \
  pi-gateway-crowdsec-journal.service \
  pi-gateway-container-watchdog.service pi-gateway-container-watchdog.timer \
  pi-data-symlink.service pi-data-symlink.timer pi-data-symlink-repair.service \
  pi-gateway-recover-ro.service pi-gateway-ensure-fstab.service \
  pi-ssd-health.service pi-ssd-health.timer \
  pi-ssd-watch.service pi-ssd-watch.path \
  pi-gateway-dns-fallback.service \
  pi-gateway-ts-panel-ports.service \
  pi-gateway-quake.service pi-gateway-quake.timer \
  pi-ssd-data.service
do
  install_unit "$unit"
done
run_root systemctl disable pi-gateway-dns-fallback.service 2>/dev/null || true
run_root systemctl daemon-reload
run_root systemctl reset-failed pi-gateway-dns-fallback.service pi-gateway-boot-notify.service 2>/dev/null || true
run_root systemctl enable pi-gateway-boot-notify.service 2>/dev/null || true
run_root systemctl enable --now pi-gateway-health.timer pi-gateway-notify-outbox.timer pi-gateway-ops.socket pi-gateway-dns6-firewall.timer \
  pi-gateway-container-watchdog.timer pi-data-symlink.timer \
  pi-gateway-backup.timer pi-gateway-adguard-filters.timer \
  pi-fleet-maintenance.timer \
  pi-gateway-crowdsec-journal.service 2>/dev/null || true
run_root systemctl disable --now pi-personal-ops-sync.timer pi-personal-ops-sync.service 2>/dev/null || true
run_root rm -f /etc/systemd/system/pi-personal-ops-sync.timer /etc/systemd/system/pi-personal-ops-sync.service 2>/dev/null || true
if [[ -f /mnt/ssd/openbot-native/OpenBot/Shared/Data/personal-ops.db ]]; then
  run_root systemctl enable --now pi-personal-reminders.timer
fi
log "OK systemd core/health/watchdog/fallback/boot units"

# Ops broker client on PATH for the sandboxed agents and operators.
run_root ln -sfn "${LIB_DIR}/scripts/pi/pi-gateway-ops" /usr/local/bin/pi-gateway-ops

# OpenBot agents: no sudo, no Docker socket, read-only repo/state (see ops broker).
# LoadState works unprivileged; "systemctl cat" fails on the root-only tavily drop-in.
if [[ "$(systemctl show -p LoadState --value openbot.service 2>/dev/null)" == "loaded" ]]; then
  _sandbox_src="${REMOTE_DIR}/host/systemd/openbot.service.d/50-pi-gateway-sandbox.conf"
  _sandbox_dst=/etc/systemd/system/openbot.service.d/50-pi-gateway-sandbox.conf
  # Never hide an installed gateway owner behind the unmanaged profile's empty mount.
  _user_units="/home/${_pi_state_user}/.config/systemd"
  if [[ -L "$_user_units" || -L "$_user_units/user" ]]; then
    log "Refusing OpenBot sandbox: verify linked user unit tree first"
    exit 1
  fi
  for _unit_dir in "$_user_units/user" /etc/systemd/{system,user} /usr/lib/systemd/{system,user} /run/systemd/system; do
    [[ -d "$_unit_dir" ]] || continue
    _owner="$(find "$_unit_dir" -name 'hermes*.service' -print -quit)" || exit 1
    if [[ -n "$_owner" ]]; then
      log "Managed Hermes unit found; refusing unmanaged OpenBot sandbox"
      exit 1
    fi
  done
  unset _user_units _unit_dir _owner
  _sandbox_tmp="$(mktemp)"
  sed -e "s|/home/PI_USER|/home/${_pi_state_user}|g" "$_sandbox_src" >"$_sandbox_tmp"
  if ! run_root cmp -s "$_sandbox_tmp" "$_sandbox_dst" 2>/dev/null; then
    run_root install -o root -g root -m 644 -D "$_sandbox_tmp" "$_sandbox_dst"
    run_root systemctl daemon-reload
    log "OpenBot sandbox installed; restart in a maintenance window to activate"
  fi
  rm -f "$_sandbox_tmp"
  unset _sandbox_src _sandbox_dst _sandbox_tmp
  _stall_src="${REMOTE_DIR}/host/systemd/openbot.service.d/60-pi-gateway-devin-stall.conf"
  _stall_dst=/etc/systemd/system/openbot.service.d/60-pi-gateway-devin-stall.conf
  if [[ -f "$_stall_src" ]] && ! run_root cmp -s "$_stall_src" "$_stall_dst" 2>/dev/null; then
    run_root install -o root -g root -m 644 -D "$_stall_src" "$_stall_dst"
    run_root systemctl daemon-reload
    log "OpenBot Devin stall drop-in installed; takes effect on next OpenBot start"
  fi
  unset _stall_src _stall_dst
  _mem_src="${REMOTE_DIR}/host/systemd/openbot.service.d/pi-gateway.conf"
  _mem_dst=/etc/systemd/system/openbot.service.d/pi-gateway.conf
  _ob_root="${OPENBOT_DATA_ROOT:-/mnt/ssd/openbot-native}"
  if [[ -d "$_ob_root" ]]; then
    run_root install -d -o "$_pi_state_user" -g "$_pi_state_user" -m 0700 "${_ob_root}/tmp"
  fi
  unset _ob_root
  _mem_changed=0
  if [[ -f "$_mem_src" ]] && ! run_root cmp -s "$_mem_src" "$_mem_dst" 2>/dev/null; then
    run_root install -o root -g root -m 644 -D "$_mem_src" "$_mem_dst"
    _mem_changed=1
  fi
  # Remove persistent set-property drift under /etc/systemd/system.control so SSOT drop-in wins.
  for _ctrl_f in /etc/systemd/system.control/openbot.service.d/50-MemoryHigh.conf \
                 /etc/systemd/system.control/openbot.service.d/50-MemoryMax.conf \
                 /etc/systemd/system.control/openbot.service.d/50-MemorySwapMax.conf; do
    if run_root test -e "$_ctrl_f" 2>/dev/null; then
      run_root rm -f "$_ctrl_f"
      _mem_changed=1
    fi
  done
  if [[ "$_mem_changed" -eq 1 && -f "$_mem_src" ]]; then
    run_root systemctl daemon-reload
    mapfile -t _mem_props < <(grep -E '^(MemoryHigh|MemoryMax|MemorySwapMax)=' "$_mem_src" || true)
    if [[ "${#_mem_props[@]}" -gt 0 ]]; then
      run_root systemctl set-property --runtime openbot.service "${_mem_props[@]}" 2>/dev/null || true
    fi
    log "OpenBot memory drop-in synced from SSOT and applied runtime (no service restart)"
  fi
  unset _mem_src _mem_dst _mem_changed _ctrl_f _mem_props
fi

# Keep kernel sysctl (zram swappiness + network tuning) synced with repo SSOT on code deploys.
_sysctl_src="${REMOTE_DIR}/host/sysctl/99-pi-gateway.conf"
_sysctl_dst=/etc/sysctl.d/99-pi-gateway.conf
if [[ -f "$_sysctl_src" ]] && ! run_root cmp -s "$_sysctl_src" "$_sysctl_dst" 2>/dev/null; then
  run_root install -o root -g root -m 644 "$_sysctl_src" "$_sysctl_dst"
  run_root /usr/sbin/sysctl -p "$_sysctl_dst" >/dev/null 2>&1 || log "WARN: sysctl -p kismi hata"
  log "OK sysctl 99-pi-gateway.conf synced and applied"
fi
unset _sysctl_src _sysctl_dst

if [[ -f "${REMOTE_DIR}/host/udev/99-pi-gateway-jmicron.rules" ]]; then
  run_root install -o root -g root -m 644 \
    "${REMOTE_DIR}/host/udev/99-pi-gateway-jmicron.rules" \
    /etc/udev/rules.d/99-pi-gateway-jmicron.rules
  run_root udevadm control --reload-rules 2>/dev/null || true
  run_root udevadm trigger --action=change --subsystem-match=block --sysname-match='sd[a-z]' 2>/dev/null || true
  run_root udevadm settle --timeout=5 2>/dev/null || true
  log "OK udev 99-pi-gateway-jmicron.rules"
fi
run_root systemctl disable --now smartmontools.service smartd.service 2>/dev/null || true
