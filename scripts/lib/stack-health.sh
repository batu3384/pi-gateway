#!/usr/bin/env bash
# shellcheck shell=bash
# Stack sagligi ve kurtarma kilidi (health-check, watchdog, recover-ro)
# recover-ro TimeoutStartSec (360) altinda kalmali; waiter biraz daha uzun bekler
STACK_RECOVER_WAIT_SEC="${STACK_RECOVER_WAIT_SEC:-330}"
STACK_LOCK_FILE="${STACK_LOCK_FILE:-/run/pi-gateway/stack-recover.lock}"
STORAGE_DEGRADED_FLAG="${STORAGE_DEGRADED_FLAG:-/run/pi-gateway/storage-degraded}"
STACK_RECOVER_COOLDOWN_SEC="${STACK_RECOVER_COOLDOWN_SEC:-180}"
STACK_RECOVER_COOLDOWN_DEGRADED_SEC="${STACK_RECOVER_COOLDOWN_DEGRADED_SEC:-900}"
STACK_RECOVER_COOLDOWN_FILE="${STACK_RECOVER_COOLDOWN_FILE:-/run/pi-gateway/stack-recover-cooldown}"
STACK_BOOT_GRACE_SEC="${STACK_BOOT_GRACE_SEC:-120}"
SSD_HOTPLUG_STATE_FILE="${SSD_HOTPLUG_STATE_FILE:-/var/lib/pi-gateway/ssd-hotplug-mounted}"
SSD_HOTPLUG_DEBOUNCE_SEC="${SSD_HOTPLUG_DEBOUNCE_SEC:-30}"
PI_GATEWAY_RUNTIME_DIR="${PI_GATEWAY_RUNTIME_DIR:-/run/pi-gateway}"
# SSD canlilik (probe / soft-reset) — ayni dizinde veya REMOTE_DIR
_STACK_HEALTH_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" && pwd)"
if [[ -f "${_STACK_HEALTH_DIR}/ssd-alive.sh" ]]; then
  # shellcheck source=ssd-alive.sh
  source "${_STACK_HEALTH_DIR}/ssd-alive.sh"
elif [[ -n "${REMOTE_DIR:-}" && -f "${REMOTE_DIR}/scripts/lib/ssd-alive.sh" ]]; then
  # shellcheck source=ssd-alive.sh
  source "${REMOTE_DIR}/scripts/lib/ssd-alive.sh"
fi
unset _STACK_HEALTH_DIR
# /run/pi-gateway owner yazabilir olsun (root hotplug sonrasi stuck flag onleme)
ensure_runtime_dir() {
  local owner
  owner="$(pi_user_from_remote_dir "${REMOTE_DIR:-/home/${PI_USER:-pi}/pi-gateway}")"
  if [[ "${EUID}" -eq 0 ]]; then
    mkdir -p "$PI_GATEWAY_RUNTIME_DIR"
    chown "${owner}:${owner}" "$PI_GATEWAY_RUNTIME_DIR" 2>/dev/null || true
    chmod 775 "$PI_GATEWAY_RUNTIME_DIR" 2>/dev/null || true
  else
    mkdir -p "$PI_GATEWAY_RUNTIME_DIR" 2>/dev/null \
      || sudo -n mkdir -p "$PI_GATEWAY_RUNTIME_DIR" 2>/dev/null || true
    # Called on every health tick: only escalate when ownership or mode drifted.
    if [[ "$(stat -c '%U:%G:%a' "$PI_GATEWAY_RUNTIME_DIR" 2>/dev/null)" != "${owner}:${owner}:775" ]]; then
      sudo -n chown "${owner}:${owner}" "$PI_GATEWAY_RUNTIME_DIR" 2>/dev/null || true
      sudo -n chmod 775 "$PI_GATEWAY_RUNTIME_DIR" 2>/dev/null || true
    fi
  fi
}
runtime_rm() {
  local path="$1"
  rm -f "$path" 2>/dev/null && return 0
  if [[ "${EUID}" -eq 0 ]]; then
    rm -f "$path" 2>/dev/null || return 1
  else
    sudo rm -f "$path" 2>/dev/null || return 1
  fi
}
runtime_write() {
  local path="$1" content="$2" owner
  ensure_runtime_dir
  if { printf '%s\n' "$content" >"$path"; } 2>/dev/null; then
    return 0
  fi
  owner="$(pi_user_from_remote_dir "${REMOTE_DIR:-/home/${PI_USER:-pi}/pi-gateway}")"
  if [[ "${EUID}" -eq 0 ]]; then
    printf '%s\n' "$content" >"$path"
    [[ -n "$owner" && "$owner" != "root" ]] && chown "${owner}:${owner}" "$path" 2>/dev/null || true
  else
    printf '%s\n' "$content" | sudo tee "$path" >/dev/null
    [[ -n "$owner" && "$owner" != "root" ]] && sudo chown "${owner}:${owner}" "$path" 2>/dev/null || true
  fi
}
needs_ssd_storage() {
  # hybrid/ssd-data: ayri /mnt/ssd veri diski
  [[ "${STORAGE_TYPE:-hybrid}" == "hybrid" || "${STORAGE_TYPE:-}" == "ssd-data" ]]
}
# SSD yok ama data/ symlink degil (SD uzerinde native agac) — paneller calisabilir
sd_data_native_ok() {
  local remote="${REMOTE_DIR:-}"
  [[ -n "$remote" && -d "${remote}/data" && ! -L "${remote}/data" ]]
}
# SSD yokken Unbound+AdGuard (core-dns) SD uzerinde — varsayilan acik.
# STORAGE_FALLBACK_SD=true ayni yolu acar (geriye uyum).
# Ikisi de false ise fail-closed (DNS de dusebilir).
dns_degraded_on_ssd_loss() {
  [[ "${DNS_DEGRADED_ON_SSD_LOSS:-true}" == "true" ]] \
    || [[ "${STORAGE_FALLBACK_SD:-false}" == "true" ]]
}
# ssd-root: OS root USB/SSD uzerinde olmali (mmcblk yasak)
is_ssd_root_mode() {
  [[ "${STORAGE_TYPE:-hybrid}" == "ssd-root" || "${STORAGE_TYPE:-hybrid}" == "ssd" ]]
}
root_on_ssd() {
  local src
  src="$(findmnt -n -o SOURCE / 2>/dev/null || true)"
  [[ -n "$src" ]] || return 1
  ! echo "$src" | grep -q 'mmcblk'
}
pi_user_from_remote_dir() {
  local remote_dir="$1"
  if [[ "$remote_dir" =~ /home/([^/]+)/ ]]; then
    echo "${BASH_REMATCH[1]}"
  else
    echo "${PI_USER:-pi}"
  fi
}
root_rw_ok() {
  ! findmnt -n -o OPTIONS / 2>/dev/null | tr ',' '\n' | grep -qx 'ro'
}
docker_data_root() {
  docker info 2>/dev/null | awk -F': ' '/Docker Root Dir/{print $2; exit}'
}
# ENABLE_DOCKER_SSD=true iken daemon root beklenen SSD yolunda mi
docker_ssd_root_ok() {
  [[ "${ENABLE_DOCKER_SSD:-false}" == "true" ]] || return 0
  local expected="${DOCKER_SSD_ROOT:-/mnt/ssd/docker}"
  local actual
  actual="$(docker_data_root)"
  [[ -n "$actual" && "$actual" == "$expected" ]] || return 1
  if [[ "${CONTAINERD_ON_SSD:-false}" == "true" ]] && [[ -f /etc/containerd/config.toml ]]; then
    local croot
    croot="$(grep -E '^root\s*=' /etc/containerd/config.toml 2>/dev/null | head -1 | sed -n 's/.*"\([^"]*\)".*/\1/p')"
    [[ "$croot" == "${CONTAINERD_SSD_ROOT:-/mnt/ssd/containerd}" ]] || return 1
  fi
  return 0
}
# libnetwork sandbox store (local-kv.db) — SSD I/O sonrasi false-green mount yakalar.
# Konteyner run/pull yok: recovery sirasinda imaj cekmek SSD flap'te asilir.
docker_sandbox_ok() {
  command -v docker >/dev/null 2>&1 || return 1
  systemctl is-active --quiet docker 2>/dev/null || return 1
  local net="pi-gw-sb-$$"
  if timeout 8 docker network create --internal "$net" >/dev/null 2>&1; then
    docker network rm "$net" >/dev/null 2>&1 || true
    return 0
  fi
  docker network rm "$net" >/dev/null 2>&1 || true
  return 1
}
# bind-mount unbound.conf process reload etmez. Recreate AdGuard'ı düşürür (depends_on).
unbound_conf_stale() {
  local conf="${REMOTE_DIR}/config/unbound/unbound.conf"
  local started_rfc started_epoch conf_mtime
  [[ -n "${REMOTE_DIR:-}" && -f "$conf" ]] || return 1
  docker inspect unbound >/dev/null 2>&1 || return 1
  started_rfc="$(docker inspect -f '{{.State.StartedAt}}' unbound 2>/dev/null || true)"
  [[ -n "$started_rfc" ]] || return 1
  started_epoch="$(date -d "$started_rfc" +%s 2>/dev/null || true)"
  [[ -n "$started_epoch" ]] || return 1
  conf_mtime="$(stat -c %Y "$conf" 2>/dev/null || true)"
  [[ -n "$conf_mtime" ]] || return 1
  (( conf_mtime > started_epoch + 15 ))
}
recover_lock_acquire() {
  [[ "${SKIP_RECOVER_LOCK:-false}" == "true" ]] && return 0
  acquire_recover_lock_wait
}
recover_lock_release() {
  [[ "${SKIP_RECOVER_LOCK:-false}" == "true" ]] && return 0
  release_recover_lock
}
storage_degraded() {
  # Flag presence only. Do NOT auto-clear here — hotplug/recover must clear after stack restore.
  [[ -f "${STORAGE_DEGRADED_FLAG}" ]]
}
storage_restore_pending() {
  storage_degraded || return 1
  declare -F ssd_mount_healthy >/dev/null 2>&1 || return 1
  ssd_mount_healthy
}
set_storage_degraded() {
  ensure_runtime_dir
  if touch "$STORAGE_DEGRADED_FLAG" 2>/dev/null; then
    return 0
  fi
  runtime_write "$STORAGE_DEGRADED_FLAG" ""
}
clear_storage_degraded() {
  [[ -f "$STORAGE_DEGRADED_FLAG" ]] || return 0
  if runtime_rm "$STORAGE_DEGRADED_FLAG"; then
    return 0
  fi
  logger -t pi-gateway-recover "HATA: degraded flag silinemedi: $STORAGE_DEGRADED_FLAG"
  echo "[stack-health] HATA: degraded flag silinemedi: $STORAGE_DEGRADED_FLAG" >&2
  return 1
}
stop_openbot_for_storage() {
  local marker="${PI_GATEWAY_RUNTIME_DIR}/openbot-resume"
  systemctl is-active --quiet openbot.service 2>/dev/null || return 0
  ensure_runtime_dir
  mkdir "$marker" 2>/dev/null || [[ -d "$marker" ]] || return 1
  if [[ "${EUID}" -eq 0 ]]; then
    systemctl stop openbot.service
  else
    sudo -n systemctl stop openbot.service
  fi
}

resume_openbot_after_storage() {
  local marker="${PI_GATEWAY_RUNTIME_DIR}/openbot-resume"
  [[ -d "$marker" ]] || return 0
  if storage_degraded || ! ssd_mount_healthy; then return 1; fi
  if ! systemctl is-active --quiet openbot.service; then
    systemctl is-enabled --quiet openbot.service || return 1
    if [[ "${EUID}" -eq 0 ]]; then
      systemctl start openbot.service || return 1
    else
      sudo -n systemctl start openbot.service || return 1
    fi
  fi
  systemctl is-active --quiet openbot.service || return 1
  rmdir "$marker" || [[ ! -d "$marker" ]]
}

# SSD kopunca optional app + monitoring durdur (hotplug/recover-ro tek kaynak; docker stop profil bagimsiz)
degraded_stop_optional_apps() {
  local remote_dir="${1:-${REMOTE_DIR:-}}"
  local svc
  for svc in gatus crowdsec dozzle docker-socket-proxy netalertx victoriametrics grafana node-exporter openbot; do
    docker stop "$svc" >/dev/null 2>&1 || true
  done
  stop_openbot_for_storage || echo "[stack-health] OpenBot stop failed" >&2
  [[ -n "$remote_dir" ]] || true
}
mark_stack_recover_cooldown() {
  ensure_runtime_dir
  runtime_write "$STACK_RECOVER_COOLDOWN_FILE" "$(date +%s)" || {
    logger -t pi-gateway-recover "WARN: cooldown yazilamadi"
    return 0
  }
}
stack_recover_suppressed() {
  local last_ts now uptime_sec cooldown
  if recover_service_running; then
    return 0
  fi
  # SSD returned while degraded: recovery is the next state transition, never suppress it.
  if storage_restore_pending; then
    return 1
  fi
  cooldown="$STACK_RECOVER_COOLDOWN_SEC"
  if storage_degraded; then
    cooldown="$STACK_RECOVER_COOLDOWN_DEGRADED_SEC"
  fi
  if [[ -f "$STACK_RECOVER_COOLDOWN_FILE" ]]; then
    last_ts="$(cat "$STACK_RECOVER_COOLDOWN_FILE" 2>/dev/null || echo 0)"
    [[ "$last_ts" =~ ^[0-9]+$ ]] || last_ts=0
    now="$(date +%s)"
    if (( now - last_ts < cooldown )); then
      return 0
    fi
  fi
  uptime_sec="$(awk '{print int($1)}' /proc/uptime 2>/dev/null || echo 9999)"
  if (( uptime_sec < STACK_BOOT_GRACE_SEC )) && ! stack_fully_healthy; then
    return 0
  fi
  return 1
}
# Degraded: sadece DNS core (mount sart degil). Tam saglik: gateway dahil.
stack_dns_core_ok() {
  systemctl is-active --quiet docker 2>/dev/null || return 1
  container_health_ok 'adguard' || return 1
  container_health_ok 'unbound' || return 1
  return 0
}
# 0 = ayakta (Running + healthy|none). Restarting docker ps'te görünür — false-green olmasin.
container_health_ok() {
  local name="$1"
  local running health
  running="$(timeout 8 docker inspect -f '{{.State.Running}} {{.State.Status}}' "$name" 2>/dev/null)" || return 1
  [[ "$running" == "true running" ]] || return 1
  health="$(timeout 8 docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$name" 2>/dev/null)" || return 1
  [[ "$health" == "healthy" || "$health" == "none" ]]
}
# 0 = core ayakta, 1 = bozuk (isim = donus kodu)
stack_core_ok() {
  if needs_ssd_storage && ! storage_degraded; then
    if declare -F ssd_mount_healthy >/dev/null 2>&1; then
      ssd_mount_healthy || return 1
    else
      mountpoint -q /mnt/ssd 2>/dev/null || return 1
    fi
  fi
  stack_dns_core_ok || return 1
  # Degraded DNS-only: Caddy panel opsiyonel — DNS ayaktaysa core OK
  if storage_degraded; then
    return 0
  fi
  if [[ "${ENABLE_CADDY:-true}" == "true" ]]; then
    container_health_ok 'caddy' || return 1
  fi
  return 0
}
stack_gateway_ok() {
  local domain="${LAN_DOMAIN:-home}"
  local code
  local resolve_ip="${PI_STATIC_IP:-127.0.0.1}"
  if [[ "${ENABLE_TLS:-false}" == "true" ]]; then
    code="$(curl -sk -o /dev/null -w '%{http_code}' --max-time 5 \
      --resolve "gateway.${domain}:443:${resolve_ip}" \
      "https://gateway.${domain}/" 2>/dev/null)" || return 1
  else
    code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 \
      -H "Host: gateway.${domain}" "http://${resolve_ip}/" 2>/dev/null)" || return 1
  fi
  [[ "$code" == "200" || "$code" == "401" || "$code" == "302" || "$code" == "307" ]]
}
stack_fully_healthy() {
  stack_core_ok || return 1
  if storage_degraded; then
    return 0
  fi
  if [[ "${ENABLE_CADDY:-true}" == "true" ]]; then
    stack_gateway_ok
  else
    return 0
  fi
}
recover_service_running() {
  local state
  state="$(systemctl show -p ActiveState --value pi-gateway-recover-ro.service 2>/dev/null || true)"
  [[ "$state" == "activating" || "$state" == "start" ]] && return 0
  # Script dogrudan cagrildiginda systemd activating olmayabilir — non-blocking flock probe (root kilidini de gorur)
  if [[ -f "$STACK_LOCK_FILE" ]]; then
    if command -v flock >/dev/null 2>&1; then
      ! flock -n "$STACK_LOCK_FILE" true 2>/dev/null && return 0
    else
      fuser -s "$STACK_LOCK_FILE" 2>/dev/null && return 0
    fi
  fi
  return 1
}
wait_for_recover_service() {
  local waited=0
  while recover_service_running && (( waited < STACK_RECOVER_WAIT_SEC )); do
    sleep 2
    waited=$((waited + 2))
  done
  ! recover_service_running
}
acquire_recover_lock_wait() {
  local owner
  owner="$(pi_user_from_remote_dir "${REMOTE_DIR:-/home/${PI_USER:-pi}/pi-gateway}")"
  mkdir -p "$(dirname "$STACK_LOCK_FILE")" 2>/dev/null || return 1
  [[ ! -L "$STACK_LOCK_FILE" ]] || return 1
  touch "$STACK_LOCK_FILE" 2>/dev/null || return 1
  if [[ "${EUID}" -eq 0 ]]; then
    chown -h "${owner}:${owner}" "$STACK_LOCK_FILE" 2>/dev/null || true
  fi
  chmod 664 "$STACK_LOCK_FILE" 2>/dev/null || true
  exec {STACK_LOCK_FD}>>"$STACK_LOCK_FILE" || return 1
  flock -w "${STACK_RECOVER_WAIT_SEC}" "$STACK_LOCK_FD" || {
    exec {STACK_LOCK_FD}>&- 2>/dev/null || true
    unset STACK_LOCK_FD
    return 1
  }
}
release_recover_lock() {
  [[ -n "${STACK_LOCK_FD:-}" ]] || return 0
  flock -u "$STACK_LOCK_FD" 2>/dev/null || true
  exec {STACK_LOCK_FD}>&- 2>/dev/null || true
  unset STACK_LOCK_FD
}
ensure_public_state_dir() {
  local owner pub_dir pub_file tmp
  owner="$(pi_user_from_remote_dir "${REMOTE_DIR:-/home/${PI_USER:-pi}/pi-gateway}")"
  pub_dir="${PI_GATEWAY_PUBLIC_DIR:-/var/lib/pi-gateway/public}"
  pub_file="${pub_dir}/state.json"
  mkdir -p "$pub_dir" 2>/dev/null || sudo mkdir -p "$pub_dir" 2>/dev/null || return 1
  if [[ "${EUID}" -eq 0 ]]; then
    chown -h "${owner}:${owner}" "$pub_dir" 2>/dev/null || true
    chmod 755 "$pub_dir" 2>/dev/null || true
  fi
  if [[ ! -f "$pub_file" ]]; then
    tmp="$(mktemp)"
    if [[ -f /var/lib/pi-gateway/state.json && ! -L /var/lib/pi-gateway/state.json ]]; then
      cp /var/lib/pi-gateway/state.json "$tmp"
    else
      printf '{"ts":"","ssd_mount_healthy":1,"storage_degraded":0}\n' >"$tmp"
    fi
    if [[ "${EUID}" -eq 0 ]]; then
      install -o "$owner" -g "$owner" -m 644 "$tmp" "$pub_file" 2>/dev/null || cp "$tmp" "$pub_file"
    else
      install -m 644 "$tmp" "$pub_file" 2>/dev/null || sudo install -o "$owner" -g "$owner" -m 644 "$tmp" "$pub_file" 2>/dev/null || true
    fi
    rm -f "$tmp"
  fi
}
run_compose_up() {
  local remote_dir="$1"
  local pi_user="$2"
  local lib="${PI_GATEWAY_LIB_DIR:-/usr/local/lib/pi-gateway}"
  local script
  # Root systemd birimlerinde yalnizca root-owned lib (trust boundary); non-root/dev ortamlarda REMOTE_DIR once
  if [[ "${EUID}" -eq 0 ]]; then
    [[ -x "${lib}/scripts/pi/recover-compose-up.sh" ]] || return 1
    script="${lib}/scripts/pi/recover-compose-up.sh"
  elif [[ -f "${remote_dir}/scripts/pi/recover-compose-up.sh" ]]; then
    script="${remote_dir}/scripts/pi/recover-compose-up.sh"
  elif [[ -x "${lib}/scripts/pi/recover-compose-up.sh" ]]; then
    script="${lib}/scripts/pi/recover-compose-up.sh"
  else
    script="${remote_dir}/scripts/pi/recover-compose-up.sh"
  fi
  if [[ "${EUID}" -eq 0 ]]; then
    runuser -u "$pi_user" -- env \
      REMOTE_DIR="$remote_dir" \
      COMPOSE_RECOVER_MODE="${COMPOSE_RECOVER_MODE:-}" \
      bash "$script"
  else
    REMOTE_DIR="$remote_dir" COMPOSE_RECOVER_MODE="${COMPOSE_RECOVER_MODE:-}" bash "$script"
  fi
}
recover_script_path() {
  local remote_dir="$1"
  local lib="${PI_GATEWAY_LIB_DIR:-/usr/local/lib/pi-gateway}"
  # Root iken yalnizca root-owned /usr/local/lib; non-root/Mac testlerinde REMOTE_DIR once
  if [[ "${EUID}" -eq 0 ]]; then
    [[ -x "${lib}/scripts/pi/recover-readonly-root.sh" ]] || return 1
    echo "${lib}/scripts/pi/recover-readonly-root.sh"
  elif [[ -f "${remote_dir}/scripts/pi/recover-readonly-root.sh" ]]; then
    echo "${remote_dir}/scripts/pi/recover-readonly-root.sh"
  elif [[ -x "${lib}/scripts/pi/recover-readonly-root.sh" ]]; then
    echo "${lib}/scripts/pi/recover-readonly-root.sh"
  else
    echo "${remote_dir}/scripts/pi/recover-readonly-root.sh"
  fi
}
apply_adguard_rewrites_best_effort() {
  local remote_dir="${1:-${REMOTE_DIR:-}}"
  local lib="${PI_GATEWAY_LIB_DIR:-/usr/local/lib/pi-gateway}"
  local script
  local pi_user
  local rc=0
  if [[ "${EUID}" -eq 0 ]]; then
    [[ -x "${lib}/scripts/pi/apply-adguard-rewrites.sh" ]] || return 0
    script="${lib}/scripts/pi/apply-adguard-rewrites.sh"
  elif [[ -f "${remote_dir}/scripts/pi/apply-adguard-rewrites.sh" ]]; then
    script="${remote_dir}/scripts/pi/apply-adguard-rewrites.sh"
  elif [[ -x "${lib}/scripts/pi/apply-adguard-rewrites.sh" ]]; then
    script="${lib}/scripts/pi/apply-adguard-rewrites.sh"
  else
    script="${remote_dir}/scripts/pi/apply-adguard-rewrites.sh"
  fi
  [[ -x "$script" || -f "$script" ]] || return 0
  pi_user="$(pi_user_from_remote_dir "$remote_dir")"
  if [[ "${EUID}" -eq 0 ]]; then
    runuser -u "$pi_user" -- env REMOTE_DIR="$remote_dir" bash "$script" >/dev/null 2>&1 || rc=$?
  else
    REMOTE_DIR="$remote_dir" bash "$script" >/dev/null 2>&1 || rc=$?
  fi
  if [[ "$rc" -ne 0 ]]; then
    logger -t pi-gateway-recover "WARN adguard rewrite basarisiz (exit $rc)"
    echo "[stack-health] WARN: adguard rewrite basarisiz (exit $rc)" >&2
  fi
  return 0
}
trigger_stack_recover() {
  local remote_dir="${1:-${REMOTE_DIR:-/home/${USER:-pi}/pi-gateway}}"
  local script
  script="$(recover_script_path "$remote_dir")"
  [[ -f "$script" ]] || return 1
  wait_for_recover_service || true
  if ! storage_restore_pending && stack_fully_healthy && root_rw_ok; then
    apply_adguard_rewrites_best_effort "$remote_dir"
    return 0
  fi
  if stack_recover_suppressed; then
    logger -t pi-gateway-recover "recover atlandi (cooldown/boot grace)"
    return 1
  fi
  if REMOTE_DIR="$remote_dir" bash "$script"; then
    mark_stack_recover_cooldown
    stack_fully_healthy && root_rw_ok
  else
    return 1
  fi
}
