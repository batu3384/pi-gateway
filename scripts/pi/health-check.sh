#!/usr/bin/env bash
set -euo pipefail
REMOTE_DIR="${REMOTE_DIR:-/home/${USER}/pi-gateway}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
_PG_ENV_LIB="${SCRIPT_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)}/../lib/env-file.sh"
PG_SCRIPT_NAME="$(basename "$0")"
# shellcheck source=../lib/env-file.sh
source "${_PG_ENV_LIB:?}"
read_remote_dotenv || { echo "[${PG_SCRIPT_NAME:-script}] HATA: .env dotenv parser hatasi" >&2; exit 1; }
# shellcheck source=../lib/adguard-api.sh
source "$SCRIPT_DIR/../lib/adguard-api.sh"
# shellcheck source=../lib/unbound-dnssec.sh
source "$SCRIPT_DIR/../lib/unbound-dnssec.sh"
# shellcheck source=../lib/stack-health.sh
source "$SCRIPT_DIR/../lib/stack-health.sh"
# Prefer the root-owned verified copy when running from /usr/local/lib/pi-gateway;
# fall back to REMOTE_DIR only in uninstalled/dev runs.
_pi_home_script() {
  local name="$1"
  local lib_dir="${PI_GATEWAY_LIB_DIR:-/usr/local/lib/pi-gateway}"
  if [[ "$SCRIPT_DIR" == "${lib_dir}"* && -f "${SCRIPT_DIR}/${name}" ]]; then
    printf '%s\n' "${SCRIPT_DIR}/${name}"
  elif [[ -f "${REMOTE_DIR}/scripts/pi/${name}" ]]; then
    printf '%s\n' "${REMOTE_DIR}/scripts/pi/${name}"
  else
    printf '%s\n' "${SCRIPT_DIR}/${name}"
  fi
}
DOCKER_OK=1
DOCKER_INVENTORY=1
# timeout(1) builtin `command` calistiramaz — PATH'teki docker binary sart.
docker() {
  [[ "${DOCKER_OK}" == "1" ]] || return 1
  timeout 8 /usr/bin/docker "$@"
}
LOG_TAG="pi-gateway-health"
PI_STATIC_IP="${PI_STATIC_IP:-127.0.0.1}"
LAN_DOMAIN="${LAN_DOMAIN:-home}"
ADGUARD_WEB_PORT="${ADGUARD_WEB_PORT:-8080}"
UNBOUND_PORT="${UNBOUND_PORT:-5335}"
STACK_AUTO_RECOVER="${STACK_AUTO_RECOVER:-true}"
agh_rewrite_ok() {
  grep -qx "${PI_STATIC_IP}" < <(timeout 2 dig +tcp +time=1 +tries=1 +short @"${PI_STATIC_IP}" "gateway.${LAN_DOMAIN}" A 2>/dev/null)
}
fail=0
FAILURES=()
sd_fail=0
note_fail() {
  logger -t "$LOG_TAG" "FAIL $1"
  FAILURES+=("$1")
  fail=1
}
# Yedek SLA — journal'da FAIL degil SLO (OnFailure/journal grep kirlenmesin)
slo_note() {
  logger -t "$LOG_TAG" "SLO $1"
  FAILURES+=("$1")
  fail=1
}
# SD sagligi (SSD kurtarma yok — pi-ssd-health.timer). SD RO recover kapali.
if ! SD_HEALTH_AUTO_RECOVER=false SSD_HEALTH_AUTO=false REMOTE_DIR="$REMOTE_DIR" bash "$SCRIPT_DIR/check-sd-health.sh"; then
  fail=1
  sd_fail=1
fi
if ! timeout 8 /usr/bin/docker info >/dev/null 2>&1; then
  if agh_rewrite_ok; then
    logger -t "$LOG_TAG" "WARN docker-cli-timeout — DNS ayakta, recover yok"
    DOCKER_OK=0
    DOCKER_INVENTORY=0
  else
    DOCKER_OK=0
    DOCKER_INVENTORY=0
    note_fail "docker-unresponsive"
  fi
  # rewrite OK olsa bile arm (USB overlay ölecek; proxy bind-wait)
  bash "$(_pi_home_script dns-host-fallback.sh)" start || true
fi
# rewrite yoksa recover :53 bos birakmasin (docker info hâlâ OK olabilir — USB overlay)
if ! agh_rewrite_ok; then
  bash "$(_pi_home_script dns-host-fallback.sh)" start || true
fi
if [[ "${DOCKER_OK}" == "1" ]] && [[ "$STACK_AUTO_RECOVER" == "true" ]] && {
  storage_restore_pending || ! stack_fully_healthy || ! root_rw_ok
}; then
  if stack_recover_suppressed; then
    logger -t "$LOG_TAG" "stack recover atlandi (cooldown/boot grace)"
  else
    logger -t "$LOG_TAG" "stack/root auto-recover tetikleniyor"
    if ! bash "$SCRIPT_DIR/recover-stack.sh"; then
      note_fail "stack-recover-failed"
    fi
  fi
fi
_DOCKER_PS=""
_DOCKER_ALL=""
if [[ "${DOCKER_INVENTORY}" == "1" ]]; then
_DOCKER_PS="$(docker ps --format '{{.Names}} {{.Status}}' 2>/dev/null || true)"
# One listing reused below; each docker CLI call costs ~0.15 CPU-s on the Pi.
_DOCKER_ALL="$(docker ps -a --format '{{.Names}}' 2>/dev/null || true)"
if ! grep -qE '^unbound Up' <<<"$_DOCKER_PS"; then
  note_fail "container unbound down"
fi
if ! grep -qE '^adguard Up' <<<"$_DOCKER_PS"; then
  note_fail "container adguard down"
fi
if storage_degraded; then
  logger -t "$LOG_TAG" "storage-degraded: core DNS modu (caddy/panel opsiyonel)"
  [[ -d "${REMOTE_DIR}/data" && ! -L "${REMOTE_DIR}/data" ]] || note_fail "storage-degraded-data-missing"
else
  if [[ "${ENABLE_CADDY:-true}" == "true" ]]; then
    if ! grep -qE '^caddy Up' <<<"$_DOCKER_PS"; then
      note_fail "container caddy down"
    fi
    if ! stack_gateway_ok; then
      note_fail "gateway-http"
    fi
  fi
  if is_ssd_root_mode; then
    root_on_ssd || note_fail "root-still-on-sd-mmcblk"
    [[ -d "${REMOTE_DIR}/data" && ! -L "${REMOTE_DIR}/data" ]] || note_fail "data-native-missing"
  elif [[ "${STORAGE_TYPE:-hybrid}" == "hybrid" || "${STORAGE_TYPE:-hybrid}" == "ssd-data" ]]; then
    if [[ ! -L "${REMOTE_DIR}/data" ]] || [[ "$(readlink -f "${REMOTE_DIR}/data")" != "/mnt/ssd/pi-gateway-data" ]]; then
      if declare -F ssd_mount_healthy >/dev/null 2>&1 && ssd_mount_healthy; then
        note_fail "data-ssd-symlink-broken"
      else
        logger -t "$LOG_TAG" "WARN data symlink (SSD yok — pi-ssd-health.timer sahip)"
      fi
    fi
    if declare -F ssd_mount_healthy >/dev/null 2>&1; then
      ssd_mount_healthy || logger -t "$LOG_TAG" "WARN ssd-unhealthy (pi-ssd-health.timer sahip)"
    elif ! mountpoint -q /mnt/ssd 2>/dev/null; then
      logger -t "$LOG_TAG" "WARN ssd-unmounted (pi-ssd-health.timer sahip)"
    fi
  fi
  optional_down() {
    local name="$1"
    # "Restarting" ve "Up (unhealthy)" docker ps'te görünür — false-green olmasin
    if ! grep -qE "^${name} Up" <<<"$_DOCKER_PS" || grep -qE "^${name} Up.*\(unhealthy\)" <<<"$_DOCKER_PS"; then
      note_fail "optional-${name}-down"
    fi
  }
  optional_vaultwarden_ok() {
    local vw_port="${VAULTWARDEN_PORT:-8222}"
    if grep -qE '^vaultwarden Up' <<<"$_DOCKER_PS" \
      && ! grep -qE '^vaultwarden Up.*\(unhealthy\)' <<<"$_DOCKER_PS" \
      && curl -fsS --max-time 3 "http://127.0.0.1:${vw_port}/alive" >/dev/null 2>&1; then
      return 0
    fi
    note_fail "optional-vaultwarden-down"
  }
  optional_victoriametrics_ok() {
    if grep -qE '^victoriametrics Up' <<<"$_DOCKER_PS" \
      && curl -fsS --max-time 3 http://127.0.0.1:9090/health >/dev/null 2>&1; then
      return 0
    fi
    note_fail "optional-victoriametrics-down"
  }
  [[ "${ENABLE_CADDY:-true}" == "true" ]] && optional_down glance
  [[ "${ENABLE_GATUS:-true}" == "true" ]] && optional_down gatus
  optional_netalertx_ok() {
    local heal="${REMOTE_DIR}/scripts/pi/ensure-netalert-db-access.sh"
    local ignore="${REMOTE_DIR}/config/netalertx/ignore_plugin" _na_logs
    [[ -x "$heal" ]] || heal="${SCRIPT_DIR}/ensure-netalert-db-access.sh"
    if [[ ! -f "$ignore" ]]; then
      logger -t "$LOG_TAG" "netalertx ignore_plugin yok — compose dizin bind eder"
      note_fail "optional-netalertx-ignore-plugin"
    fi
    if grep -qE '^netalertx ' <<<"$_DOCKER_PS"; then
      _na_logs="$(docker logs netalertx --since 15m --tail 500 2>&1 || true)"
      if [[ -n "$_na_logs" ]] && grep -q 'database disk image is malformed' <<<"$_na_logs"; then
        note_fail "optional-netalertx-sqlite-malformed"
        return 0
      fi
      if [[ "$_na_logs" == *"[DBCLNP]"* ]] && [[ "$_na_logs" == *"sqlite3.OperationalError"* ]]; then
        logger -t "$LOG_TAG" "WARN NetAlertX cleanup database error in recent logs"
      fi
      _na_names="$(docker ps --format '{{.Names}}' 2>/dev/null || true)"
      grep -qx 'netalertx' <<<"$_na_names" && return 0
    fi
    if [[ -x "$heal" ]]; then
      logger -t "$LOG_TAG" "netalertx down — db integrity + start"
      if ! bash "$heal"; then
        note_fail "optional-netalertx-db-check"
        return 0
      fi
    else
      note_fail "optional-netalertx-db-check-unavailable"
      return 0
    fi
    sleep 2
    _na_names="$(docker ps --format '{{.Names}}' 2>/dev/null || true)"
    grep -qx 'netalertx' <<<"$_na_names" && return 0
    note_fail "optional-netalertx-down"
  }
  [[ "${ENABLE_NETALERTX:-false}" == "true" ]] && optional_netalertx_ok
  [[ "${ENABLE_DOZZLE:-false}" == "true" ]] && optional_down dozzle
  [[ "${ENABLE_CROWDSEC:-true}" == "true" ]] && optional_down crowdsec
  [[ "${ENABLE_MONITORING:-true}" == "true" ]] && optional_victoriametrics_ok
  [[ "${ENABLE_GRAFANA:-false}" == "true" ]] && optional_down grafana
  [[ "${ENABLE_MONITORING:-true}" == "true" ]] && optional_down node-exporter
  [[ "${ENABLE_VAULTWARDEN:-false}" == "true" ]] && optional_vaultwarden_ok
fi
fi
unbound_answers() {
  dns_positive_a_ok 127.0.0.1 "$UNBOUND_PORT" && return 0
  sleep 1
  dns_positive_a_ok 127.0.0.1 "$UNBOUND_PORT"
}
if ! unbound_answers; then
  note_fail "unbound:${UNBOUND_PORT}"
elif ! unbound_dnssec_ad_ok "${UNBOUND_PORT}"; then
  note_fail "unbound-dnssec-ad"
fi
if ! grep -q 'forward-tls-upstream: yes' "${REMOTE_DIR}/config/unbound/unbound.conf" 2>/dev/null; then
  note_fail "unbound-dot-conf"
fi
# bind-mount: up -d process reload etmez; cache'li dig yaniltir. Restart AdGuard'i dusurur (depends_on).
unbound_conf_stale && note_fail "unbound-stale-conf"
if grep -qx adguard <<<"$_DOCKER_ALL"; then
  _agh_health="$(docker inspect adguard --format '{{if .State.Health}}{{.State.Health.Status}}{{end}}' 2>/dev/null || true)"
  if [[ "$_agh_health" != "healthy" ]]; then
    _agh_started="$(docker inspect -f '{{.State.StartedAt}}' adguard 2>/dev/null || true)"
    if [[ -n "$_agh_started" ]]; then
      _agh_logs="$(docker logs adguard --since "$_agh_started" 2>&1 || true)"
    else
      _agh_logs="$(docker logs adguard --since 5m 2>&1 || true)"
    fi
    if grep -qiE 'freelist|bbolt|panic.*sessions|panic.*stats' <<<"$_agh_logs"; then
      _bbolt="${SCRIPT_DIR}/repair-adguard-bbolt.sh"
      [[ -f "$_bbolt" ]] || _bbolt="${REMOTE_DIR}/scripts/pi/repair-adguard-bbolt.sh"
      if [[ ! -x "$_bbolt" ]]; then
        note_fail "adguard-bbolt-repair-missing"
      else
        _bbolt_rc=0
        REMOTE_DIR="$REMOTE_DIR" bash "$_bbolt" || _bbolt_rc=$?
        case "$_bbolt_rc" in
          0)
            logger -t "$LOG_TAG" "adguard bbolt — auto-heal OK"
            ;;
          12)
            logger -t "$LOG_TAG" "adguard bbolt — restart recovery OK"
            ;;
          10)
            logger -t "$LOG_TAG" "adguard bbolt auto-heal skip (bu calisma temiz)"
            ;;
          11)
            logger -t "$LOG_TAG" "WARN adguard bbolt auto-heal deferred"
            note_fail "adguard-bbolt-repair-deferred"
            ;;
          *)
            logger -t "$LOG_TAG" "WARN adguard bbolt auto-heal basarisiz (rc=$_bbolt_rc)"
            note_fail "adguard-bbolt-repair-failed"
            ;;
        esac
      fi
    fi
  fi
  unset _agh_logs _agh_health _agh_started _bbolt _bbolt_rc
fi
adguard_dns_ok() {
  dns_positive_a_ok "$PI_STATIC_IP" 53 2 || return 1
  dns_block_a_ok "$PI_STATIC_IP" || return 1
  dns_block_aaaa_ok "$PI_STATIC_IP" || return 1
  if [[ "${ADGUARD_AAAA_DISABLED:-true}" =~ ^(true|1|yes)$ ]]; then
    dns_disabled_aaaa_ok "$PI_STATIC_IP"
  fi
}
agh_dns_config_ok() {
  local base="$1" cookie="$2"
  # Desired values go to python's environment (a prefix on the first pipeline
  # element would only reach agh_dns_info).
  agh_dns_info "$base" "$cookie" | \
  ADGUARD_BLOCKED_TTL="${ADGUARD_BLOCKED_TTL:-60}" \
  ADGUARD_RATELIMIT_SUBNET_IPV4="${ADGUARD_RATELIMIT_SUBNET_IPV4:-32}" \
  ADGUARD_RATELIMIT_SUBNET_IPV6="${ADGUARD_RATELIMIT_SUBNET_IPV6:-128}" \
  ADGUARD_UPSTREAM_TIMEOUT="${ADGUARD_UPSTREAM_TIMEOUT:-2}" \
  ADGUARD_CACHE_TTL_MIN="${ADGUARD_CACHE_TTL_MIN:-0}" \
  ADGUARD_CACHE_OPTIMISTIC="${ADGUARD_CACHE_OPTIMISTIC:-false}" \
  ADGUARD_AAAA_DISABLED="${ADGUARD_AAAA_DISABLED:-true}" \
  python3 -c "
import json, os, sys
d = json.load(sys.stdin)
upstream = d.get('upstream_dns') or []
udp_ok = any(str(u).startswith('udp://127.0.0.1:') for u in upstream)
tcp_off = not any(str(u).startswith('tcp://') for u in upstream)
ptr_ok = d.get('use_private_ptr_resolvers') is False
ttl_ok = d.get('blocked_response_ttl') == int(os.environ['ADGUARD_BLOCKED_TTL'])
v4_ok = int(d.get('ratelimit_subnet_len_ipv4') or 0) == int(os.environ['ADGUARD_RATELIMIT_SUBNET_IPV4'])
v6_ok = int(d.get('ratelimit_subnet_len_ipv6') or 0) == int(os.environ['ADGUARD_RATELIMIT_SUBNET_IPV6'])
opt_want = os.environ['ADGUARD_CACHE_OPTIMISTIC'].lower() in ('true', '1', 'yes')
opt_ok = bool(d.get('cache_optimistic')) is opt_want
to_ok = int(d.get('upstream_timeout') or 0) == int(os.environ['ADGUARD_UPSTREAM_TIMEOUT'])
ttl_min_ok = int(d.get('cache_ttl_min') or 0) == int(os.environ['ADGUARD_CACHE_TTL_MIN'])
aaaa_want = os.environ['ADGUARD_AAAA_DISABLED'].lower() in ('true', '1', 'yes')
aaaa_ok = bool(d.get('disable_ipv6')) is aaaa_want
fb = [str(u) for u in (d.get('fallback_dns') or [])]
fb_ok = 'tls://1.1.1.2' in fb and 'https://1.1.1.2/dns-query' in fb and 'tls://9.9.9.9' in fb
print('1' if udp_ok and tcp_off and ptr_ok and ttl_ok and v4_ok and v6_ok and opt_ok and to_ok and ttl_min_ok and aaaa_ok and fb_ok else '0')
" 2>/dev/null || echo 0
}
if ! adguard_dns_ok; then
  sleep 1
  if ! adguard_dns_ok && [[ "${ADGUARD_AUTO_HEAL:-false}" == "true" ]]; then
    logger -t "$LOG_TAG" "adguard drift — auto-heal (light)"
    if ! REMOTE_DIR="$REMOTE_DIR" bash "$(_pi_home_script ensure-adguard-blocking.sh)" --fix-light; then
      logger -t "$LOG_TAG" "WARN adguard auto-heal (light) basarisiz"
    fi
  fi
fi
if ! adguard_dns_ok; then
  note_fail "adguard-dns-block"
fi
bash "$(_pi_home_script dns-host-fallback.sh)" ensure || true
if ! agh_rewrite_ok; then
  note_fail "adguard-rewrite-gateway.${LAN_DOMAIN}"
  logger -t "$LOG_TAG" "AGH API skip — rewrite yok (USB/filter-0 false-fail)"
fi
if [[ -n "${AGH_ADMIN_PASSWORD:-}" ]] && agh_rewrite_ok; then
  COOKIE="$(mktemp)"
  trap 'rm -f "${COOKIE:-}"' EXIT
  BASE="http://127.0.0.1:${ADGUARD_WEB_PORT}"
  _filters_py="${SCRIPT_DIR}/../lib/adguard-filters.py"
  [[ -f "$_filters_py" ]] || _filters_py="${REMOTE_DIR}/scripts/lib/adguard-filters.py"
  _filter_in_progress="${ADGUARD_FILTER_IN_PROGRESS_FILE:-/run/pi-gateway/adguard-filters.in_progress}"
  if agh_login "$BASE" "$COOKIE" "${AGH_ADMIN_USER:-admin}" "$AGH_ADMIN_PASSWORD" 3; then
    filter_governance_ok=true
    _filter_state="${ADGUARD_FILTER_STATE_PATH:-/var/lib/pi-gateway/adguard-filter-state.json}"
    _filter_last_success="$(
      python3 - "$_filter_state" <<'PY'
import json
import sys
from datetime import datetime

try:
    value = json.loads(open(sys.argv[1], encoding="utf-8").read()).get("last_success_at")
    print(datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp())
except (OSError, TypeError, ValueError, json.JSONDecodeError):
    print("")
PY
    )"
    if [[ -n "$_filter_last_success" ]] && awk -v now="$(date +%s)" \
      -v last="$_filter_last_success" \
      -v max_age="${ADGUARD_FILTER_SCHEDULED_SLA_SEC:-93600}" \
      'BEGIN { exit !(now - last > max_age) }'; then
      logger -t "$LOG_TAG" "adguard filter scheduled SLA asildi"
      filter_governance_ok=false
    fi
    [[ -n "$_filter_last_success" ]] || filter_governance_ok=false
    unset _filter_state _filter_last_success
    if rules="$(agh_enabled_rules "$BASE" "$COOKIE")"; then
      :
    else
      case "$?" in
        2) note_fail "adguard-filtering-off" ;;
        *) note_fail "adguard-filter-status-unknown" ;;
      esac
      rules=0
      filter_governance_ok=false
    fi
    rewrites="$(curl -fsS --max-time 15 -b "$COOKIE" "${BASE}/control/rewrite/list" | python3 -c "
import json,sys
print(len(json.load(sys.stdin)))
" 2>/dev/null || echo 0)"
    dns_ok="$(agh_dns_config_ok "$BASE" "$COOKIE")"
    if [[ -f "$_filter_in_progress" ]]; then
      _ip_now="$(date +%s)"
      _ip_mt="$(stat -c %Y "$_filter_in_progress" 2>/dev/null || echo 0)"
      _ip_max="${ADGUARD_FILTER_IN_PROGRESS_MAX_SEC:-900}"
      if [[ "$_ip_mt" =~ ^[0-9]+$ && "$_ip_max" =~ ^[0-9]+$ ]] \
        && (( _ip_now - _ip_mt > _ip_max )); then
        logger -t "$LOG_TAG" "adguard filter in_progress stale ($((_ip_now - _ip_mt))s) — silindi"
        rm -f "$_filter_in_progress" 2>/dev/null || true
      fi
      unset _ip_now _ip_mt _ip_max
    fi
    if [[ -f "$_filter_in_progress" ]]; then
      logger -t "$LOG_TAG" "adguard filter apply suruyor — auto-heal ve governance skip"
    else
      if [[ -f "$_filters_py" ]]; then
        _gov_rc=0
        REMOTE_DIR="$REMOTE_DIR" BASE="$BASE" COOKIE="$COOKIE" \
          ADGUARD_FILTER_PROFILE="${ADGUARD_FILTER_PROFILE:-balanced}" \
          python3 "$_filters_py" --governance-check || _gov_rc=$?
        # rc 3 = last refresh was refused but the live lists are valid: a warning for the
        # filter service alert, not a core failure (DNS filtering keeps working).
        if [[ "$_gov_rc" -eq 3 ]]; then
          logger -t "$LOG_TAG" "WARN adguard filter refresh held (live lists OK)"
        elif [[ "$_gov_rc" -ne 0 ]]; then
          filter_governance_ok=false
        fi
      fi
      [[ "${rules:-0}" -ge "${ADGUARD_MIN_FILTER_RULES:-100000}" ]] || filter_governance_ok=false
      if [[ "$filter_governance_ok" == "true" ]]; then
        if systemctl is-failed --quiet pi-gateway-adguard-filters.service 2>/dev/null; then
          logger -t "$LOG_TAG" "adguard filter unit failed ama canli listeler OK — reset-failed"
          systemctl reset-failed pi-gateway-adguard-filters.service 2>/dev/null || true
        fi
      else
        if [[ "${ADGUARD_AUTO_HEAL:-false}" == "true" ]]; then
          logger -t "$LOG_TAG" "adguard-filter-governance — auto-heal (filters)"
          if ! ADGUARD_FILTER_FORCE_REFRESH=true REMOTE_DIR="$REMOTE_DIR" \
            bash "$(_pi_home_script apply-adguard-filters.sh)"; then
            logger -t "$LOG_TAG" "WARN adguard filter auto-heal basarisiz"
          fi
          if [[ -f "$_filters_py" ]] && REMOTE_DIR="$REMOTE_DIR" BASE="$BASE" COOKIE="$COOKIE" \
            ADGUARD_FILTER_PROFILE="${ADGUARD_FILTER_PROFILE:-balanced}" \
            python3 "$_filters_py" --governance-check 2>/dev/null; then
            filter_governance_ok=true
          fi
          rules="$(agh_enabled_rules "$BASE" "$COOKIE")" || filter_governance_ok=false
          [[ "${rules:-0}" -ge "${ADGUARD_MIN_FILTER_RULES:-100000}" ]] || filter_governance_ok=false
        fi
        [[ "$filter_governance_ok" == "true" ]] \
          || note_fail "adguard-filter-governance"
        [[ "${rules:-0}" -ge "${ADGUARD_MIN_FILTER_RULES:-100000}" ]] \
          || note_fail "adguard-filter-rules-low(${rules:-0})"
      fi
    fi
    expected_rewrites="${ADGUARD_MIN_REWRITES:-}"
    if [[ -z "$expected_rewrites" ]]; then
      expected_rewrites=3
      [[ "${ENABLE_GATUS:-true}" == "true" ]] && expected_rewrites=$((expected_rewrites + 1))
      [[ "${ENABLE_DOZZLE:-false}" == "true" ]] && expected_rewrites=$((expected_rewrites + 1))
      [[ "${ENABLE_NETALERTX:-false}" == "true" ]] && expected_rewrites=$((expected_rewrites + 1))
      [[ "${ENABLE_GRAFANA:-false}" == "true" ]] && expected_rewrites=$((expected_rewrites + 1))
    fi
    [[ "${rewrites:-0}" -ge "$expected_rewrites" ]] || note_fail "adguard-rewrites-low(${rewrites:-0})"
    [[ "$dns_ok" == "1" ]] || {
      if [[ "${ADGUARD_DNS_AUTO_HEAL:-true}" == "true" ]]; then
        logger -t "$LOG_TAG" "adguard-dns-config-drift — auto-heal (dns)"
        if ! REMOTE_DIR="$REMOTE_DIR" bash "$(_pi_home_script apply-adguard-dns.sh)"; then
          logger -t "$LOG_TAG" "WARN adguard dns auto-heal basarisiz"
        fi
        dns_ok="$(agh_dns_config_ok "$BASE" "$COOKIE")"
      fi
      [[ "$dns_ok" == "1" ]] || note_fail "adguard-dns-config-drift"
    }
  else
    note_fail "adguard-api-login"
  fi
  rm -f "$COOKIE"
fi
_mtime_sec() {
  stat -c %Y "$1" 2>/dev/null || stat -f %m "$1" 2>/dev/null || echo 0
}
_age_units() {
  local path="$1" unit="$2" now mt diff
  now="$(date +%s)"
  mt="$(_mtime_sec "$path")"
  [[ "$mt" =~ ^[0-9]+$ ]] || mt=0
  diff=$(( now - mt ))
  (( diff < 0 )) && diff=0
  echo $(( diff / unit ))
}

# Offsite backup SLA (SSD restic alone ≠ 3-2-1). Marker: make backup-pull
# Degraded: data disk yok — SLA fail systemd spam olmasin
if storage_degraded; then
  logger -t "$LOG_TAG" "WARN offsite/drill SLA atlandi (storage-degraded)"
elif [[ "${ENABLE_RESTIC:-true}" == "true" ]]; then
  max_age="${OFFSITE_BACKUP_MAX_AGE_DAYS:-7}"
  marker="/var/lib/pi-gateway/last-offsite-backup"
  if [[ "$max_age" != "0" ]]; then
    if [[ ! -f "$marker" ]]; then
      if [[ "${WEAK_BACKUP_OK:-}" == "yes" ]]; then
        logger -t "$LOG_TAG" "WARN offsite-backup-missing WEAK_BACKUP_OK=yes"
      else
        slo_note "offsite-backup-missing"
      fi
    else
      age_days="$(_age_units "$marker" 86400)"
      if (( age_days > max_age )); then
        if [[ "${WEAK_BACKUP_OK:-}" == "yes" ]]; then
          logger -t "$LOG_TAG" "WARN offsite-backup-stale(${age_days}d) WEAK_BACKUP_OK=yes"
        else
          slo_note "offsite-backup-stale(${age_days}d)"
        fi
      fi
    fi
  fi
fi
# Local config snapshot (pi-gateway-backup.service)
if [[ "${ENABLE_RESTIC:-true}" == "true" ]] && ! storage_degraded; then
  local_max_h="${LOCAL_BACKUP_MAX_AGE_HOURS:-26}"
  if systemctl is-failed --quiet pi-gateway-backup.service 2>/dev/null; then
    slo_note "local-backup-failed"
  fi
  if [[ "$local_max_h" != "0" ]]; then
    latest_local="$(find "$REMOTE_DIR/backups" -maxdepth 1 -type d -name '20*' 2>/dev/null | sort | tail -1)"
    if [[ -z "$latest_local" ]]; then
      slo_note "local-backup-missing"
    else
      local_age_h="$(_age_units "$latest_local" 3600)"
      if (( local_age_h > local_max_h )); then
        slo_note "local-backup-stale(${local_age_h}h)"
      fi
    fi
  fi
fi
# Cloud offsite (B2/R2) when enabled
if [[ "${RESTIC_OFFSITE_ENABLED:-false}" == "true" ]] && [[ "${ENABLE_RESTIC:-true}" == "true" ]] \
  && ! storage_degraded; then
  cloud_max="${RESTIC_OFFSITE_COPY_MAX_AGE_DAYS:-3}"
  cloud_marker="/var/lib/pi-gateway/last-restic-offsite-copy"
  if [[ "$cloud_max" != "0" ]]; then
    if [[ ! -f "$cloud_marker" ]]; then
      slo_note "restic-offsite-missing"
    else
      cloud_age="$(_age_units "$cloud_marker" 86400)"
      if (( cloud_age > cloud_max )); then
        slo_note "restic-offsite-stale(${cloud_age}d)"
      fi
    fi
  fi
fi
# Backup restore drill SLA (Mac: make backup-restore-drill)
drill_max="${BACKUP_DRILL_MAX_AGE_DAYS:-30}"
drill_marker="/var/lib/pi-gateway/last-backup-restore-drill"
drill_failure_marker="/var/lib/pi-gateway/last-backup-restore-drill-failure"
if [[ "$drill_max" != "0" ]] && [[ "${ENABLE_RESTIC:-true}" == "true" ]] && ! storage_degraded; then
  if [[ -f "$drill_failure_marker" ]] \
    && { [[ ! -f "$drill_marker" ]] || [[ "$drill_failure_marker" -nt "$drill_marker" ]]; }; then
    slo_note "backup-restore-drill-failed"
  fi
  if [[ ! -f "$drill_marker" ]]; then
    if [[ "${WEAK_BACKUP_OK:-}" == "yes" ]]; then
      logger -t "$LOG_TAG" "WARN backup-restore-drill-missing WEAK_BACKUP_OK=yes"
    else
      slo_note "backup-restore-drill-missing"
    fi
  else
    drill_age="$(_age_units "$drill_marker" 86400)"
    if (( drill_age > drill_max )); then
      if [[ "${WEAK_BACKUP_OK:-}" == "yes" ]]; then
        logger -t "$LOG_TAG" "WARN backup-restore-drill-stale(${drill_age}d) WEAK_BACKUP_OK=yes"
      else
        slo_note "backup-restore-drill-stale(${drill_age}d)"
      fi
    fi
  fi
fi
# Failed Pi Gateway systemd unitleri gorunur kalsin (boot-notify, fleet, reminders sessizce kalmasin)
_failed_units="$(systemctl --failed --no-legend --plain 2>/dev/null \
  | awk '{print $1}' \
  | grep -E '^(pi-gateway-|pi-ssd-|pi-data-|pi-fleet-|pi-personal-)' \
  | grep -Ev '^(pi-gateway-health\.service|pi-gateway-adguard-filters\.service|pi-gateway-backup\.service)$' || true)"
if [[ -n "$_failed_units" ]]; then
  while IFS= read -r _fu; do
    [[ -n "$_fu" ]] || continue
    note_fail "optional-failed-unit(${_fu})"
  done <<<"$_failed_units"
fi
unset _failed_units _fu
# Watchdog self-supervision: alert if expected watchdog timer is inactive or heartbeat is stale (>15 min).
if systemctl is-active --quiet pi-fleet-watchdog.timer 2>/dev/null; then
  _wd_hb="/var/lib/pi-gateway/watchdog-heartbeat.txt"
  _wd_max="${WATCHDOG_HEARTBEAT_MAX_AGE_SEC:-900}"
  if [[ ! -f "$_wd_hb" ]]; then
    note_fail "optional-watchdog-heartbeat-missing"
  else
    _wd_age=$(( $(date +%s) - $(_mtime_sec "$_wd_hb") ))
    if (( _wd_age > _wd_max )); then
      note_fail "optional-watchdog-stale($((_wd_age / 60))m)"
    fi
  fi
  unset _wd_hb _wd_max _wd_age
elif [[ "${OPENBOT_JARVIS_AUTOMATION:-false}" == "true" ]] || systemctl is-active --quiet openbot.service 2>/dev/null; then
  note_fail "optional-watchdog-timer-inactive"
fi
_reap_sh="$SCRIPT_DIR/../lib/reap-dead-docker-scopes.sh"
if [[ -f "$_reap_sh" ]]; then
  # shellcheck source=../lib/reap-dead-docker-scopes.sh
  source "$_reap_sh"
  _reap_out="$(reap_dead_docker_scopes 2>&1)" || true
  [[ -n "${_reap_out}" ]] && logger -t "$LOG_TAG" "$_reap_out"
fi
# SSD varken DNS-only fail'leri ayır (cascade: container/gateway/ssd symlink)
health_is_dns_only_fail() {
  local f="$1"
  case "$f" in
    unbound:*|unbound-dot-conf|unbound-stale-conf|unbound-dnssec-ad|container\ unbound\ down|adguard-block-test|adguard-block-aaaa|adguard-rewrite-*|adguard-dns-config-drift|adguard-filter-rules-low|adguard-rewrites-low)
      return 0
      ;;
    *)
      return 1
      ;;
  esac
}
health_is_slo_fail() {
  local f="$1"
  case "$f" in
    offsite-*|local-backup-*|restic-offsite-*|backup-restore-drill*)
      return 0
      ;;
    *)
      return 1
      ;;
  esac
}
# Opsiyonel + yedek SLA: journal FAIL; systemd Failed / OnFailure yalnizca cekirdek fail.
exit_code=0
if [[ "$sd_fail" -eq 1 ]]; then
  # check-sd-health.sh notify_* gonderdi — OnFailure ile tekrar spam etme
  logger -t "$LOG_TAG" "SD fail — check-sd-health bildirdi (systemd OnFailure atlanir)"
elif [[ ${#FAILURES[@]} -gt 0 ]]; then
  exit_code=0
  for f in "${FAILURES[@]}"; do
    case "$f" in
      optional-*|offsite-*|local-backup-*|restic-offsite-*|backup-restore-drill*) ;;
      *) exit_code=1; break ;;
    esac
  done
elif [[ "$fail" -ne 0 ]]; then
  exit_code=1
fi
# shellcheck source=../lib/notify.sh
source "$SCRIPT_DIR/../lib/notify.sh"
host="$(hostname -s)"
if [[ "$sd_fail" -eq 1 ]]; then
  logger -t "$LOG_TAG" "SD fail — notify check-sd-health"
elif [[ ${#FAILURES[@]} -eq 0 ]]; then
  logger -t "$LOG_TAG" "OK dns stack healthy"
  notify_monitoring_stack_ok || true
  # Çekirdek DNS: OnFailure (notify_health_systemd_*) — health-dns çift bubble yok
  notify_optional_recovered || true
  notify_slo_backup_ok || true
  notify_restic_offsite_ok || true
else
  details="${FAILURES[*]}"
  has_ssd=0
  has_core=0
  has_optional=0
  has_slo=0
  _monitoring_details=()
  _optional_details=()
  for f in "${FAILURES[@]}"; do
    case "$f" in
      ssd-unmounted|ssd-unhealthy|storage-degraded*|data-ssd-symlink*|data-native-missing)
        has_ssd=1
        ;;
      optional-victoriametrics-down|optional-grafana-down|optional-node-exporter-down)
        _monitoring_details+=("$f")
        ;;
      optional-*)
        has_optional=1
        _optional_details+=("$f")
        ;;
      offsite-*|local-backup-*|restic-offsite-*|backup-restore-drill*)
        has_slo=1
        ;;
      *)
        has_core=1
        ;;
    esac
  done
  if [[ ${#_monitoring_details[@]} -gt 0 ]]; then
    notify_monitoring_stack_warn "$host" "${_monitoring_details[*]}" || true
  else
    notify_monitoring_stack_ok || true
  fi
  if [[ "$has_ssd" -eq 1 ]]; then
    notify_ssd_degraded "$host" "$details" || true
  elif [[ "$has_core" -eq 1 ]]; then
    logger -t "$LOG_TAG" "core fail — Jarvis OnFailure (health-dns yok)"
  elif [[ "$has_optional" -eq 1 ]]; then
    notify_optional_warn "$host" "${_optional_details[*]}" || true
  else
    logger -t "$LOG_TAG" "OK dns stack healthy"
    notify_optional_recovered || true
  fi
  if [[ "$has_slo" -eq 1 ]]; then
    slo_details=()
    cloud_stale=""
    cloud_missing=0
    for f in "${FAILURES[@]}"; do
      if health_is_slo_fail "$f"; then
        slo_details+=("$f")
        case "$f" in
          restic-offsite-stale*)
            cloud_stale="${f#restic-offsite-stale(}"
            cloud_stale="${cloud_stale%)}"
            ;;
          restic-offsite-missing)
            cloud_missing=1
            ;;
        esac
      fi
    done
    if [[ "$cloud_missing" -eq 1 ]]; then
      notify_restic_offsite_missing || true
    elif [[ -n "$cloud_stale" ]]; then
      notify_restic_offsite_stale "${cloud_stale%d}" || true
    else
      notify_restic_offsite_ok || true
    fi
    notify_slo_backup "$host" "${slo_details[*]}" || true
  else
    notify_slo_backup_ok || true
    notify_restic_offsite_ok || true
  fi
fi
if [[ "$exit_code" -eq 0 ]]; then
  notify_health_systemd_ok || true
  if ! storage_degraded && declare -F ssd_mount_healthy >/dev/null 2>&1 && ssd_mount_healthy; then
    if [[ "$(cat "${NOTIFY_STATE_DIR:-/var/lib/pi-gateway/notify}/ssd-degraded.state" 2>/dev/null)" == "fail" ]]; then
      notify_ssd_restored "$(hostname -s 2>/dev/null || echo pi-gateway)" \
        "Periyodik sağlık kontrolü SSD'yi doğruladı." || true
    fi
  fi
  # shellcheck source=../lib/reset-gateway-units.sh
  source "$SCRIPT_DIR/../lib/reset-gateway-units.sh"
  reset_pi_gateway_failed_units
fi
DISK_WARN_PCT="${DISK_WARN_PCT:-80}"
DISK_PRUNE_PCT="${DISK_PRUNE_PCT:-65}"
INODE_WARN_PCT="${INODE_WARN_PCT:-80}"
MEM_WARN_MB="${MEM_WARN_MB:-128}"
for mount in / /mnt/ssd; do
  if [[ "$mount" == "/" ]] || mountpoint -q "$mount" 2>/dev/null; then
    _mount_bad=0
    usage="$(df -P "$mount" 2>/dev/null | awk 'NR==2 {gsub(/%/,""); print $5}')"
    if [[ -n "${usage:-}" && "$usage" =~ ^[0-9]+$ ]] && (( 10#$usage >= DISK_WARN_PCT )); then
      notify_disk_warn "$mount" "${usage}%" || true
      logger -t "$LOG_TAG" "WARN disk ${mount} at ${usage}%"
      _mount_bad=1
    fi
    iusage="$(df -iP "$mount" 2>/dev/null | awk 'NR==2 {gsub(/%/,""); print $5}')"
    if [[ -n "${iusage:-}" && "$iusage" =~ ^[0-9]+$ ]] && (( 10#$iusage >= INODE_WARN_PCT )); then
      notify_disk_warn "$mount" "inode ${iusage}%" "Inode doluluk: ${mount}" || true
      logger -t "$LOG_TAG" "WARN inode ${mount} at ${iusage}%"
      _mount_bad=1
    fi
    if [[ "$_mount_bad" -eq 0 ]] && [[ -n "${usage:-}" && "$usage" =~ ^[0-9]+$ ]]; then
      notify_disk_ok "$mount" || true
    fi
    if [[ "$mount" == "/" ]] && [[ -n "${usage:-}" && "$usage" =~ ^[0-9]+$ ]] && (( 10#$usage >= DISK_PRUNE_PCT )); then
      REMOTE_DIR="$REMOTE_DIR" bash "$SCRIPT_DIR/prune-sd-space.sh" || \
        logger -t "$LOG_TAG" "WARN sd-prune failed"
    fi
  fi
done
mem_avail_mb="$(awk '/^MemAvailable:/ {print int($2/1024)}' /proc/meminfo 2>/dev/null || true)"
if [[ -n "${mem_avail_mb:-}" && "$mem_avail_mb" =~ ^[0-9]+$ ]]; then
  if (( 10#$mem_avail_mb < MEM_WARN_MB )); then
    notify_memory_warn "MemAvailable ${mem_avail_mb} MiB (eşik ${MEM_WARN_MB} MiB)" || true
    logger -t "$LOG_TAG" "WARN mem available ${mem_avail_mb}MiB"
  else
    notify_memory_ok || true
  fi
fi
# Coverage is evidence, not core DNS health; warn mode keeps expected ZTE DNS2 degraded state visible.
_coverage_audit="${REMOTE_DIR}/scripts/pi/audit-dns-coverage.sh"
if [[ "${ADGUARD_COVERAGE_AUDIT_ENABLED:-false}" == "true" ]] && [[ -x "$_coverage_audit" ]]; then
  _coverage_log="$(mktemp /tmp/pi-gateway-dns-coverage.XXXXXX)"
  if ! ADGUARD_COVERAGE_AUDIT_MODE=warn REMOTE_DIR="$REMOTE_DIR" \
    bash "$_coverage_audit" >"$_coverage_log" 2>&1; then
    logger -t "$LOG_TAG" "WARN dns coverage audit failed"
  fi
  rm -f "$_coverage_log"
fi
_export="${SCRIPT_DIR}/export-gateway-state.sh"
[[ -x "$_export" ]] || _export="${REMOTE_DIR}/scripts/pi/export-gateway-state.sh"
if [[ "${DOCKER_OK}" == "1" ]] && grep -qx gateway-state <<<"$_DOCKER_ALL"; then
  if ! grep -q '^gateway-state Up' <<<"$_DOCKER_PS"; then
    logger -t "$LOG_TAG" "gateway-state kapali — start"
    docker start gateway-state >/dev/null 2>&1 \
      || logger -t "$LOG_TAG" "WARN gateway-state start basarisiz"
  fi
fi
_slo="${SCRIPT_DIR}/push-slo-heartbeat.sh"
[[ -x "$_slo" ]] || _slo="${REMOTE_DIR}/scripts/pi/push-slo-heartbeat.sh"
if [[ ! -x "$_export" ]] || ! REMOTE_DIR="$REMOTE_DIR" bash "$_export" >/dev/null 2>&1; then
  logger -t "$LOG_TAG" "WARN export-gateway-state failed; skipping heartbeat"
elif [[ -x "$_slo" ]]; then
  REMOTE_DIR="$REMOTE_DIR" bash "$_slo" >/dev/null 2>&1 \
    || logger -t "$LOG_TAG" "WARN SLO heartbeat push failed"
fi
# Boot downtime hesabı. boot-notify hâlâ çalışıyorsa last-alive'a dokunma.
_boot_unit="$(systemctl is-active pi-gateway-boot-notify.service 2>/dev/null || true)"
if [[ "$_boot_unit" == "activating" ]]; then
  logger -t "$LOG_TAG" "skip last-alive (boot-notify activating)"
else
  notify_touch_alive || true
fi
if (( exit_code != 0 )); then
  mkdir -p /run/pi-gateway 2>/dev/null || true
  {
    printf 'exit_code=%s\n' "$exit_code"
    (( sd_fail )) && printf 'sd_fail=1\n'
    ((${#FAILURES[@]})) && printf 'failures=%s\n' "${FAILURES[*]}"
  } > /run/pi-gateway/health-last-exit.txt 2>/dev/null || true
else
  rm -f /run/pi-gateway/health-last-exit.txt 2>/dev/null || true
fi
exit "$exit_code"
