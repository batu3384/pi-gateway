#!/usr/bin/env bash
set -euo pipefail
export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:${PATH:-}"
REMOTE_DIR="${REMOTE_DIR:-/home/${USER}/pi-gateway}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
_PG_ENV_LIB="${SCRIPT_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)}/../lib/env-file.sh"
PG_SCRIPT_NAME="$(basename "$0")"
# shellcheck source=../lib/env-file.sh
source "${_PG_ENV_LIB:?}"
read_remote_dotenv || { echo "[${PG_SCRIPT_NAME:-script}] HATA: .env dotenv parser hatasi" >&2; exit 1; }
PI_STATIC_IP="${PI_STATIC_IP:-127.0.0.1}"
ADGUARD_WEB_PORT="${ADGUARD_WEB_PORT:-8080}"
LAN_DOMAIN="${LAN_DOMAIN:-home}"
DOZZLE_PORT="${DOZZLE_PORT:-9999}"
NETALERTX_PORT="${NETALERTX_PORT:-20211}"
NETALERTX_LISTEN_ADDR="${NETALERTX_LISTEN_ADDR:-172.17.0.1}"
UFW_ADMIN_EXPOSURE="${UFW_ADMIN_EXPOSURE:-caddy-only}"
MODEM_INVENTORY_PATH="${MODEM_INVENTORY_PATH:-${REMOTE_DIR}/data/modem-inventory.json}"
checks=0
pass=0
run_check() {
  local name="$1"; shift
  checks=$((checks + 1))
  if "$@" >/dev/null 2>&1; then
    echo "PASS $name"
    pass=$((pass + 1))
  else
    echo "FAIL $name"
  fi
}
agh_no_popup_stack() {
  local cookie rc=1
  cookie="$(mktemp)"
  if AGH_U="${AGH_ADMIN_USER:-admin}" AGH_P="${AGH_ADMIN_PASSWORD:-}" python3 -c '
import json, os, sys
print(json.dumps({"name": os.environ["AGH_U"], "password": os.environ["AGH_P"]}))
' | curl -fsS --max-time 8 -c "$cookie" -X POST "http://127.0.0.1:${ADGUARD_WEB_PORT}/control/login" \
      -H 'Content-Type: application/json' --data-binary @- >/dev/null \
    && curl -fsS --max-time 8 -b "$cookie" "http://127.0.0.1:${ADGUARD_WEB_PORT}/control/filtering/status" | python3 -c '
import json,sys
d=json.load(sys.stdin)
urls=[(f.get("url") or "") for f in d.get("filters",[])]
rules=[r for r in (d.get("user_rules") or []) if isinstance(r, str)]
if any("filter_59.txt" in u or "adblock/fake.txt" in u for u in urls):
    sys.exit(1)
if not any("graph-fallback.instagram.com" in r for r in rules):
    sys.exit(1)
'; then
    rc=0
  fi
  rm -f "$cookie"
  return "$rc"
}
CADDY_AUTH_USER="${CADDY_AUTH_USER:-${AGH_ADMIN_USER:-admin}}"
CADDY_AUTH_PASSWORD="${CADDY_AUTH_PASSWORD:-${AGH_ADMIN_PASSWORD:-}}"
_caddy_probe_deny() {
  local host="$1" resolve_ip="${PI_STATIC_IP:-127.0.0.1}" code
  if [[ "${ENABLE_TLS:-true}" == "true" ]]; then
    code="$(curl -sk -o /dev/null -w '%{http_code}' --max-time 5 \
      --resolve "${host}.${LAN_DOMAIN}:443:${resolve_ip}" \
      "https://${host}.${LAN_DOMAIN}/" 2>/dev/null || echo 000)"
  else
    code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 \
      -H "Host: ${host}.${LAN_DOMAIN}" "http://${resolve_ip}/" 2>/dev/null || echo 000)"
  fi
  [[ "$code" == "401" ]]
}
_caddy_probe_ok() {
  local host="$1" resolve_ip="${PI_STATIC_IP:-127.0.0.1}" code cfg
  cfg="$(mktemp)"
  chmod 600 "$cfg"
  CADDY_U="$CADDY_AUTH_USER" CADDY_P="$CADDY_AUTH_PASSWORD" python3 - "$cfg" <<'PY'
import json, os, sys
cred = os.environ["CADDY_U"] + ":" + os.environ["CADDY_P"]
with open(sys.argv[1], "w", encoding="utf-8") as fh:
    fh.write("user = " + json.dumps(cred) + "\n")
PY
  if [[ "${ENABLE_TLS:-true}" == "true" ]]; then
    code="$(curl -sk -K "$cfg" -o /dev/null -w '%{http_code}' --max-time 5 \
      --resolve "${host}.${LAN_DOMAIN}:443:${resolve_ip}" \
      "https://${host}.${LAN_DOMAIN}/" 2>/dev/null || echo 000)"
  else
    code="$(curl -s -K "$cfg" -o /dev/null -w '%{http_code}' --max-time 5 \
      -H "Host: ${host}.${LAN_DOMAIN}" "http://${resolve_ip}/" 2>/dev/null || echo 000)"
  fi
  rm -f "$cfg"
  [[ "$code" == "200" || "$code" == "302" || "$code" == "307" ]]
}
run_caddy_auth_checks() {
  local host="$1"
  run_check "caddy-${host}-auth-deny" _caddy_probe_deny "$host"
  run_check "caddy-${host}-auth-ok" _caddy_probe_ok "$host"
}
STORAGE_TYPE="${STORAGE_TYPE:-hybrid}"
DEGRADED=0
if [[ -f /run/pi-gateway/storage-degraded ]]; then
  DEGRADED=1
fi
if [[ "$STORAGE_TYPE" == "ssd-root" || "$STORAGE_TYPE" == "ssd" ]]; then
  run_check "root-on-ssd" bash -c '! findmnt -n -o SOURCE / | grep -q mmcblk'
  run_check "root-rw" bash -c '! findmnt -n -o OPTIONS / | tr "," "\n" | grep -qx ro'
  run_check "data-native" bash -c \
    "[[ -d '${REMOTE_DIR}/data' && ! -L '${REMOTE_DIR}/data' ]]"
  run_check "sd-health" bash -c "REMOTE_DIR='${REMOTE_DIR}' bash '${REMOTE_DIR}/scripts/pi/check-sd-health.sh'"
elif [[ "$STORAGE_TYPE" == "hybrid" || "$STORAGE_TYPE" == "ssd-data" ]]; then
  if [[ "$DEGRADED" -eq 1 ]]; then
    run_check "data-sd-fallback" bash -c \
      "[[ -d '${REMOTE_DIR}/data' && ! -L '${REMOTE_DIR}/data' ]]"
  else
    run_check "data-ssd-symlink" bash -c \
      "[[ -L '${REMOTE_DIR}/data' ]] && [[ \"\$(readlink -f '${REMOTE_DIR}/data')\" == '/mnt/ssd/pi-gateway-data' ]]"
    run_check "ssd-mounted" mountpoint -q /mnt/ssd
  fi
  if [[ -f /mnt/ssd/.docker-data-root ]]; then
    run_check "docker-ssd-root" bash -c \
      "docker info 2>/dev/null | grep -q 'Docker Root Dir: ${DOCKER_SSD_ROOT:-/mnt/ssd/docker}'"
    if [[ "${CONTAINERD_ON_SSD:-false}" == "true" ]]; then
      run_check "containerd-ssd-root" bash -c \
        "grep -E '^root\\s*=' /etc/containerd/config.toml | grep -q '${CONTAINERD_SSD_ROOT:-/mnt/ssd/containerd}'"
    fi
  fi
  run_check "root-rw" bash -c '! findmnt -n -o OPTIONS / | tr "," "\n" | grep -qx ro'
  run_check "ssd-fstab" bash -c 'grep -qE "[[:space:]]/mnt/ssd[[:space:]]" /etc/fstab'
  run_check "ssd-health-timer" systemctl is-active pi-ssd-health.timer
  if [[ "$DEGRADED" -eq 0 ]]; then
    run_check "sd-health" bash -c "REMOTE_DIR='${REMOTE_DIR}' bash '${REMOTE_DIR}/scripts/pi/check-sd-health.sh'"
  fi
fi
# shellcheck source=../lib/unbound-dnssec.sh
source "$SCRIPT_DIR/../lib/unbound-dnssec.sh"
run_check "unbound-5335" dns_positive_a_ok 127.0.0.1 5335 3
run_check "unbound-dnssec-ad" unbound_dnssec_ad_ok 5335
run_check "unbound-dnssec-sigfail" unbound_dnssec_sigfail_ok 5335
run_check "adguard-53" dns_positive_a_ok "$PI_STATIC_IP" 53 3
run_check "adguard-block" bash -c \
  "for d in doubleclick.net googletagmanager.com pagead.l.doubleclick.net; do dig +time=3 +tries=1 @${PI_STATIC_IP} \"\$d\" A | grep -Eq '0\\.0\\.0\\.0|127\\.0\\.0\\.1|NXDOMAIN' || exit 1; done"
run_check "dns-rewrite" bash -c \
  "dig +time=3 +tries=1 @${PI_STATIC_IP} gateway.${LAN_DOMAIN} A +short | grep -qx '${PI_STATIC_IP}'"
run_check "dns-rewrite-logs" bash -c \
  "dig +time=3 +tries=1 @${PI_STATIC_IP} logs.${LAN_DOMAIN} A +short | grep -qx '${PI_STATIC_IP}'"
run_check "dns-rewrite-devices" bash -c \
  "dig +time=3 +tries=1 @${PI_STATIC_IP} devices.${LAN_DOMAIN} A +short | grep -qx '${PI_STATIC_IP}'"
if [[ "${ENABLE_GRAFANA:-false}" == "true" ]]; then
  run_check "dns-rewrite-grafana" bash -c \
    "dig +time=3 +tries=1 @${PI_STATIC_IP} grafana.${LAN_DOMAIN} A +short | grep -qx '${PI_STATIC_IP}'"
fi
# Degraded: sadece DNS (+ opsiyonel caddy/glance). App panel smoke yok.
if [[ "$DEGRADED" -eq 1 ]]; then
  run_check "adguard-ui" curl -fsS --max-time 10 "http://127.0.0.1:${ADGUARD_WEB_PORT}/"
  run_check "privileged-lib-installed" test -x /usr/local/lib/pi-gateway/scripts/pi/recover-readonly-root.sh
  echo "Smoke test (degraded/core-dns): $pass/$checks passed"
  [[ "$pass" -eq "$checks" ]]
  exit $?
fi
if [[ "${ENABLE_CADDY:-true}" == "true" ]]; then
  auth_pass="${CADDY_AUTH_PASSWORD:-${AGH_ADMIN_PASSWORD:-}}"
  case "${auth_pass}" in
    ""|CHANGE_ME*|Degistir*)
      run_check "caddy-auth-configured" bash -c 'echo "CADDY_AUTH_PASSWORD/AGH_ADMIN_PASSWORD placeholder"; exit 1'
      ;;
    *)
      run_caddy_auth_checks "gateway"
      run_caddy_auth_checks "status"
      if [[ "${ENABLE_DOZZLE:-false}" == "true" ]]; then
        run_caddy_auth_checks "logs"
      fi
      run_caddy_auth_checks "dns"
      if [[ "${ENABLE_GRAFANA:-false}" == "true" ]]; then
        run_caddy_auth_checks "grafana"
      fi
      if [[ "${ENABLE_NETALERTX:-true}" == "true" ]]; then
        if [[ "${ENABLE_TLS:-true}" == "true" ]]; then
          run_check "netalertx-caddy-no-basic-auth" bash -c \
            'base="https://devices.'"${LAN_DOMAIN}"'"; resolve="--resolve devices.'"${LAN_DOMAIN}"':443:'"${PI_STATIC_IP}"'"; \
            code=$(curl -sk -o /dev/null -w "%{http_code}" --max-time 5 $resolve "$base/"); \
            [[ "$code" == "200" || "$code" == "302" ]] && \
            ! curl -skI --max-time 5 $resolve "$base/" | grep -qi "www-authenticate: Basic"'
        else
          run_check "netalertx-caddy-no-basic-auth" bash -c \
            'code=$(curl -s --max-time 10 -o /dev/null -w "%{http_code}" --max-time 5 -H "Host: devices.'"${LAN_DOMAIN}"'" "http://'"${PI_STATIC_IP}"'/"); \
            [[ "$code" == "200" || "$code" == "302" ]] && \
            ! curl -sI --max-time 5 -H "Host: devices.'"${LAN_DOMAIN}"'" "http://'"${PI_STATIC_IP}"'/" | grep -qi "www-authenticate: Basic"'
        fi
      fi
      ;;
  esac
fi
run_check "glance" curl -fsS --max-time 10 "http://127.0.0.1:3040"
if [[ "${ENABLE_GATUS:-true}" == "true" ]]; then
  run_check "gatus" curl -fsS --max-time 10 "http://127.0.0.1:${GATUS_PORT:-3001}/health"
fi
run_check "adguard-ui" curl -fsS --max-time 10 "http://127.0.0.1:${ADGUARD_WEB_PORT}/"
run_check "adguard-no-popup-stack" agh_no_popup_stack
if [[ "${ENABLE_CADDY:-true}" == "true" ]] && [[ -z "${CADDY_AUTH_PASSWORD:-}" ]]; then
  run_check "gateway-http" bash -c \
    'if [[ "${ENABLE_TLS:-false}" == "true" ]]; then code=$(curl -sk -o /dev/null -w "%{http_code}" --max-time 5 --resolve "gateway.'"${LAN_DOMAIN}"':443:'"${PI_STATIC_IP}"'" "https://gateway.'"${LAN_DOMAIN}"'/"); else code=$(curl -s --max-time 10 -o /dev/null -w "%{http_code}" --max-time 5 -H "Host: gateway.'"${LAN_DOMAIN}"'" "http://'"${PI_STATIC_IP}"'/"); fi; [[ "$code" == "200" || "$code" == "401" || "$code" == "302" || "$code" == "307" ]]'
fi
_dozzle_ok() {
  local cfg rc=1
  cfg="$(mktemp)"
  chmod 600 "$cfg"
  DOZ_U="${DOZZLE_ADMIN_USER:-admin}" DOZ_P="${DOZZLE_ADMIN_PASSWORD:-${AGH_ADMIN_PASSWORD:-}}" python3 - "$cfg" <<'PY'
import json, os, sys
cred = os.environ["DOZ_U"] + ":" + os.environ["DOZ_P"]
with open(sys.argv[1], "w", encoding="utf-8") as fh:
    fh.write("user = " + json.dumps(cred) + "\n")
PY
  curl -fsS --max-time 5 -K "$cfg" "http://127.0.0.1:${DOZZLE_PORT}/" >/dev/null && rc=0
  rm -f "$cfg"
  return "$rc"
}
# Serve being configured is not enough: its loopback Caddy backend must answer.
_tailscale_serve_ok() {
  local status code
  status="$(tailscale serve status 2>/dev/null || true)"
  grep -qE '443|https' <<<"$status" || return 1
  if grep -q '127.0.0.1:8088' <<<"$status"; then
    code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 http://127.0.0.1:8088/ || true)"
    [[ "$code" =~ ^[23][0-9][0-9]$ || "$code" == "401" ]] || return 1
  fi
}
if [[ "${ENABLE_DOZZLE:-false}" == "true" ]]; then
  run_check "dozzle" _dozzle_ok
fi
if [[ "${ENABLE_NETALERTX:-true}" == "true" ]]; then
  run_check "netalertx" bash -c \
    "for _ in 1 2 3 4 5 6; do curl -fsS --max-time 5 -L \"http://${NETALERTX_LISTEN_ADDR:-127.0.0.1}:${NETALERTX_PORT}/\" >/dev/null && exit 0; sleep 5; done; exit 1"
fi
run_check "privileged-lib-installed" test -x /usr/local/lib/pi-gateway/scripts/pi/recover-readonly-root.sh
run_check "privileged-lib-sync" diff -q \
  "${REMOTE_DIR}/scripts/lib/stack-health.sh" \
  /usr/local/lib/pi-gateway/scripts/lib/stack-health.sh
run_check "privileged-modem-inventory-sync" diff -q \
  "${REMOTE_DIR}/scripts/lib/modem_inventory.py" \
  /usr/local/lib/pi-gateway/scripts/lib/modem_inventory.py
run_check "privileged-adguard-filters-sync" diff -q \
  "${REMOTE_DIR}/scripts/pi/apply-adguard-filters.sh" \
  /usr/local/lib/pi-gateway/scripts/pi/apply-adguard-filters.sh
run_check "privileged-lib-hash" bash -c \
  '[[ -f /usr/local/lib/pi-gateway/.installed-sha256 && -f /usr/local/lib/pi-gateway/.scripts-sha256 ]] \
    && (cd /usr/local/lib/pi-gateway && sha256sum -c .installed-sha256 >/dev/null) \
    && (cd "'"${REMOTE_DIR}"'" && sha256sum -c /usr/local/lib/pi-gateway/.scripts-sha256 >/dev/null)'
run_check "privileged-lib-no-orphans" python3 -c '
from pathlib import Path
lib = Path("/usr/local/lib/pi-gateway")
expected = {ln.split(None, 1)[1].strip() for ln in (lib / ".installed-sha256").read_text().splitlines() if ln.strip()}
actual = {str(p.relative_to(lib)) for sub in ("scripts/pi", "scripts/lib") for p in (lib / sub).glob("*") if p.is_file()}
raise SystemExit(0 if actual == expected else 1)
'
run_check "systemd-no-failed-gateway-units" bash -c \
  '! systemctl --failed --no-legend --plain 2>/dev/null | grep -qE "^(pi-gateway-|pi-ssd-|pi-data-|pi-fleet-|pi-personal-|openbot)"'
if [[ "$DEGRADED" -eq 0 ]]; then
  run_check "gateway-state-json" test -f /var/lib/pi-gateway/state.json
  run_check "gateway-metrics-prom" test -f /var/lib/pi-gateway/metrics/pi_gateway.prom
  run_check "gateway-state-container" bash -c 'docker ps --format "{{.Names}}" | grep -qx gateway-state'
  if [[ "${ENABLE_CADDY:-true}" == true ]]; then
    run_check "gateway-state-http" bash "$SCRIPT_DIR/container-restart-watchdog.sh" --check-panels
  fi
fi
if [[ "${ENABLE_MONITORING:-true}" == "true" ]]; then
  run_check "victoriametrics-container" bash -c 'docker ps --format "{{.Names}}" | grep -qx victoriametrics'
  run_check "node-exporter-container" bash -c 'docker ps --format "{{.Names}}" | grep -qx node-exporter'
  run_check "victoriametrics-ready" bash -c \
    'curl -fsS --max-time 5 http://127.0.0.1:9090/health | grep -q OK'
fi
if [[ "${ENABLE_GRAFANA:-false}" == "true" ]]; then
  run_check "grafana-container" bash -c 'docker ps --format "{{.Names}}" | grep -qx grafana'
  run_check "grafana-ready" bash -c \
    'curl -fsS --max-time 5 http://127.0.0.1:'"${GRAFANA_PORT:-3030}"'/api/health | grep -q ok'
fi
if [[ "${ENABLE_CROWDSEC:-true}" == "true" ]]; then
  run_check "crowdsec" bash -c \
    'code=$(curl -s --max-time 10 -o /dev/null -w "%{http_code}" "http://127.0.0.1:8082/v1/heartbeat"); [[ "$code" == "200" || "$code" == "401" ]]'
fi
if [[ "${ENABLE_VAULTWARDEN:-false}" == "true" ]]; then
  run_check "vaultwarden-container" bash -c 'docker ps --format "{{.Names}}" | grep -qx vaultwarden'
  run_check "vaultwarden-alive" bash -c \
    'curl -fsS --max-time 5 "http://127.0.0.1:'"${VAULTWARDEN_PORT:-8222}"'/alive" >/dev/null'
fi
if [[ "${NETWORK_MODE:-router-dns}" == "adguard-dhcp" ]]; then
  run_check "adguard-dhcp-config" bash -c \
    'grep -A5 "^dhcp:" "'"${REMOTE_DIR}"'/config/adguard/AdGuardHome.yaml" | grep -q "enabled: true"'
fi
if [[ "${MODEM_INVENTORY_ENABLED:-false}" == "true" ]]; then
  run_check "modem-inventory-timer" systemctl is-active pi-gateway-modem-inventory.timer
  run_check "modem-inventory-snapshot" test -s "$MODEM_INVENTORY_PATH"
fi
if [[ "${ENABLE_UFW:-true}" == "true" ]] && [[ -x /usr/sbin/ufw ]]; then
  run_check "ufw-active" bash -c 'sudo -n /usr/sbin/ufw status | grep -q "Status: active"'
  run_check "ufw-ssh-lan" bash -c \
    "sudo -n /usr/sbin/ufw status | grep -E '22/tcp' | grep -q '${LAN_SUBNET_CIDR:-192.168.1.0/24}'"
  run_check "ufw-dns-lan" bash -c \
    "sudo -n /usr/sbin/ufw status | grep -E '53/(tcp|udp)' | grep -q '${LAN_SUBNET_CIDR:-192.168.1.0/24}'"
  if [[ "$UFW_ADMIN_EXPOSURE" == "caddy-only" ]]; then
    run_check "ufw-caddy-only" bash -c \
      "! sudo -n /usr/sbin/ufw status | grep -E 'pi-gateway (9999|8080|3001)' | grep -q '${LAN_SUBNET_CIDR:-192.168.1.0/24}'"
    run_check "adguard-ui-ufw-no-lan" bash -c \
      "! sudo -n /usr/sbin/ufw status numbered | grep -E '8080/tcp' | grep -q '${LAN_SUBNET_CIDR:-192.168.1.0/24}'"
    # Docker UFW'yi bypass eder — bind gercekten localhost olmali (AdGuard host:0.0.0.0 kasıtlı — UFW blok)
    run_check "admin-ports-localhost" bash -c \
      '! ss -lnt | grep -E ":(3040|3001|3030|5678|8082|8222|9090|9999)\\b" | grep -vE "127\\.0\\.0\\.1|\\[::1\\]" | grep -q .'
    if [[ "${ENABLE_NETALERTX:-true}" == "true" ]]; then
      run_check "netalertx-ufw-caddy-only" bash -c \
        '! sudo -n /usr/sbin/ufw status | grep -E "^'"${NETALERTX_PORT:-20211}"'/tcp\\b" | grep -q "'"${LAN_SUBNET_CIDR:-192.168.1.0/24}"'"'
    fi
  fi
fi
_tailscale_panel_assets_ok() {
  local ts_dns ts_ip gatus_ts_port spider_port
  ts_dns="$(tailscale status --json 2>/dev/null | python3 -c "import json,sys; print(json.load(sys.stdin).get('Self',{}).get('DNSName','').rstrip('.'))" 2>/dev/null || true)"
  ts_ip="$(tailscale ip -4 2>/dev/null | head -1 || true)"
  [[ -n "$ts_dns" && -n "$ts_ip" ]] || return 1
  gatus_ts_port="${GATUS_TS_PORT:-8444}"
  spider_port="${SPIDER_PANEL_PORT:-8799}"

  # Glance (/) + first JS/CSS asset
  local html asset_path
  html="$(curl -skf --max-time 6 --resolve "${ts_dns}:443:${ts_ip}" "https://${ts_dns}/" 2>/dev/null || true)"
  [[ -n "$html" ]] || return 1
  for asset_path in $(printf '%s' "$html" | grep -oE '(src|href)="[^"]+\.(js|css)[^"]*"' | head -n 2 | sed -E 's/^(src|href)="([^"]+)"/\2/'); do
    [[ "$asset_path" == /* ]] || asset_path="/${asset_path}"
    curl -skf --max-time 6 -o /dev/null --resolve "${ts_dns}:443:${ts_ip}" "https://${ts_dns}${asset_path}" || return 1
  done

  # AdGuard (/p/dns/login.html)
  curl -skf --max-time 6 -o /dev/null --resolve "${ts_dns}:443:${ts_ip}" "https://${ts_dns}/p/dns/login.html" || return 1

  # Gatus (dedicated HTTPS Serve port for root assets)
  if [[ "${ENABLE_GATUS:-true}" == "true" ]]; then
    curl -skf --max-time 6 -o /dev/null --resolve "${ts_dns}:${gatus_ts_port}:${ts_ip}" "https://${ts_dns}:${gatus_ts_port}/js/app.js" || return 1
    curl -skf --max-time 6 -o /dev/null --resolve "${ts_dns}:${gatus_ts_port}:${ts_ip}" "https://${ts_dns}:${gatus_ts_port}/css/app.css" || return 1
  fi

  # Spider (/panel/ + spider-web.js) when active
  if grep -qE ":${spider_port}\b" < <(ss -lnt 2>/dev/null || true); then
    local redir_code
    redir_code="$(curl -sk -o /dev/null -w '%{http_code}' --max-time 6 --resolve "${ts_dns}:443:${ts_ip}" "https://${ts_dns}/panel" || echo 000)"
    [[ "$redir_code" == "302" ]] || return 1
    curl -skf --max-time 6 -o /dev/null --resolve "${ts_dns}:443:${ts_ip}" "https://${ts_dns}/panel/spider-web.js" || return 1
  fi
}

if command -v tailscale >/dev/null 2>&1 && tailscale status >/dev/null 2>&1; then
  run_check "tailscale-connected" tailscale status
  case "${TAILSCALE_ACL_OWNER:-}" in
    ""|CHANGE_ME*) ;;
    *)
      run_check "tailscale-acl-rendered" test -f "${REMOTE_DIR}/config/tailscale/acl.hujson"
      run_check "tailscale-acl-owner" grep -Fq "${TAILSCALE_ACL_OWNER}" "${REMOTE_DIR}/config/tailscale/acl.hujson"
      ;;
  esac
  run_check "tailscale-serve" _tailscale_serve_ok
  run_check "tailscale-serve-assets" _tailscale_panel_assets_ok
  if [[ "${ENABLE_VAULTWARDEN:-false}" == "true" ]]; then
    run_check "tailscale-serve-vaultwarden" bash -c \
      'tailscale serve status 2>/dev/null | grep -Fq "127.0.0.1:'"${VAULTWARDEN_PORT:-8222}"'"'
  fi
fi
echo "Smoke test: $pass/$checks passed"
[[ "$pass" -eq "$checks" ]]
