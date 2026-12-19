#!/usr/bin/env bash
# Tailscale Serve: gecerli HTTPS ile Caddy'ye proxy (*.home uzaktan)
set -euo pipefail
REMOTE_DIR="${REMOTE_DIR:-/home/${USER}/pi-gateway}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
_PG_ENV_LIB="${SCRIPT_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)}/../lib/env-file.sh"
PG_SCRIPT_NAME="$(basename "$0")"
# shellcheck source=../lib/env-file.sh
source "${_PG_ENV_LIB:?}"
read_remote_dotenv || { echo "[${PG_SCRIPT_NAME:-script}] HATA: .env dotenv parser hatasi" >&2; exit 1; }
LAN_DOMAIN="${LAN_DOMAIN:-home}"
PI_IP="${PI_STATIC_IP:-}"
ADGUARD_WEB_PORT="${ADGUARD_WEB_PORT:-8080}"
NETALERTX_PORT="${NETALERTX_PORT:-20211}"
NETALERTX_LISTEN_ADDR="${NETALERTX_LISTEN_ADDR:-172.17.0.1}"
GATUS_PORT="${GATUS_PORT:-3001}"
GATUS_TS_PORT="${GATUS_TS_PORT:-8444}"
GRAFANA_PORT="${GRAFANA_PORT:-3030}"
GRAFANA_TS_PORT="${GRAFANA_TS_PORT:-8445}"
DOZZLE_PORT="${DOZZLE_PORT:-9999}"
DOZZLE_TS_PORT="${DOZZLE_TS_PORT:-8446}"
SPIDER_PANEL_PORT="${SPIDER_PANEL_PORT:-8799}"
STATE_OWNER="${PI_USER:-${SUDO_USER:-${USER:-pi}}}"
CADDYFILE="${REMOTE_DIR}/config/caddy/Caddyfile"
MARKER="${REMOTE_DIR}/config/caddy/.tailscale-serve-block"
ACL_APPLIED_MARKER="${TAILSCALE_ACL_APPLIED_MARKER:-/var/lib/pi-gateway/tailscale-acl-applied}"
log() { echo "[tailscale-serve] $*"; }
if [[ "${TS_SERVE_REQUIRE_ACL:-true}" == "true" \
  && "${TS_SERVE_ALLOW_UNVERIFIED_ACL:-false}" != "true" \
  && ! -f "$ACL_APPLIED_MARKER" ]]; then
  log "ACL uygulama kanıtı yok — Serve atlandı (API publish veya TS_SERVE_ALLOW_UNVERIFIED_ACL=true gerekli)"
  exit 0
fi
command -v tailscale >/dev/null 2>&1 || { log "tailscale yok"; exit 0; }
if ! tailscale status --json 2>/dev/null | python3 -c \
  "import json,sys; sys.exit(0 if json.load(sys.stdin).get('BackendState')=='Running' else 1)"; then
  log "Tailscale bagli degil"
  exit 0
fi
TS_DNS="$(tailscale status --json 2>/dev/null | python3 -c "
import json,sys
print(json.load(sys.stdin).get('Self',{}).get('DNSName','').rstrip('.'))
")"
[[ -n "$TS_DNS" ]] || { log "HATA: Tailscale DNS adi alinamadi"; exit 1; }
log "Tailscale panel: https://${TS_DNS}"
prev_serve="$(tailscale serve status --json)" || { log "HATA: Serve durumu okunamadı"; exit 1; }
# Only change a dedicated listener if it is empty or exclusively proxies our backend.
managed_ports="$(printf '%s' "$prev_serve" | python3 -c '
import json, sys
host, *pairs = sys.argv[1:]
state = json.load(sys.stdin) or {}
web = state.get("Web") or {}
used = {443}
for pair in pairs:
    port, backend = map(int, pair.split(":"))
    if port in used or not 1 <= port <= 65535 or not 1 <= backend <= 65535:
        sys.exit("Invalid or duplicate Serve port")
    used.add(port)
    listeners = [addr for addr in web if addr.endswith(f":{port}")]
    if not listeners and str(port) not in (state.get("TCP") or {}):
        continue
    addr = f"{host}:{port}"
    if listeners != [addr] or web[addr].get("Handlers") != {"/": {"Proxy": f"http://127.0.0.1:{backend}"}}:
        sys.exit(f"Refusing to replace unrelated Serve listener on {port}")
    print(port)
' "$TS_DNS" "${VAULTWARDEN_TS_PORT:-8443}:${VAULTWARDEN_PORT:-8222}" "$GATUS_TS_PORT:$GATUS_PORT" \
  "$GRAFANA_TS_PORT:$GRAFANA_PORT" "$DOZZLE_TS_PORT:$DOZZLE_PORT")"
# Caddy: path tabanli uzaktan erisim blogu
if [[ -f "$CADDYFILE" ]]; then
  ENABLE_GATUS="${ENABLE_GATUS:-true}" \
  ENABLE_DOZZLE="${ENABLE_DOZZLE:-false}" \
  ENABLE_NETALERTX="${ENABLE_NETALERTX:-false}" \
  ENABLE_GRAFANA="${ENABLE_GRAFANA:-false}" \
  GATUS_TS_PORT="$GATUS_TS_PORT" \
  GRAFANA_TS_PORT="$GRAFANA_TS_PORT" \
  DOZZLE_TS_PORT="$DOZZLE_TS_PORT" \
  python3 - "$CADDYFILE" "$MARKER" "$TS_DNS" "$LAN_DOMAIN" "$PI_IP" "$ADGUARD_WEB_PORT" "$NETALERTX_PORT" "$NETALERTX_LISTEN_ADDR" <<'PY'
import os
import subprocess
import sys
from pathlib import Path
caddyfile, marker, ts_dns, domain, pi_ip, agh_port, nax_port, nax_host = sys.argv[1:9]
path = Path(caddyfile)
text = path.read_text()
start = f"# BEGIN TAILSCALE PANEL {ts_dns}"
end = f"# END TAILSCALE PANEL {ts_dns}"
gatus_on = os.environ["ENABLE_GATUS"] == "true"
dozzle_on = os.environ["ENABLE_DOZZLE"] == "true"
nax_on = os.environ["ENABLE_NETALERTX"] == "true"
graf_on = os.environ["ENABLE_GRAFANA"] == "true"
gatus_ts_port = os.environ.get("GATUS_TS_PORT", "8444")
graf_ts_port = os.environ.get("GRAFANA_TS_PORT", "8445")
doz_ts_port = os.environ.get("DOZZLE_TS_PORT", "8446")

status_block = (
    f"\thandle /p/status* {{\n\t\tredir https://{ts_dns}:{gatus_ts_port}/ 302\n\t}}"
    if gatus_on
    else '\thandle /p/status* {\n\t\trespond "Gatus disabled" 404\n\t}'
)
logs_block = (
    f"\thandle /p/logs* {{\n\t\tredir https://{ts_dns}:{doz_ts_port}/ 302\n\t}}"
    if dozzle_on
    else '\thandle /p/logs* {\n\t\trespond "Dozzle disabled (ENABLE_DOZZLE=false)" 404\n\t}'
)
devices_block = (
    f"\thandle /p/devices* {{\n\t\turi strip_prefix /p/devices\n\t\treverse_proxy {nax_host}:{nax_port} {{\n\t\t\theader_down Location / /p/devices/\n\t\t}}\n\t}}"
    if nax_on
    else '\thandle /p/devices* {\n\t\trespond "NetAlertX disabled" 404\n\t}'
)
grafana_block = (
    f"\thandle /p/grafana* {{\n\t\tredir https://{ts_dns}:{graf_ts_port}/ 302\n\t}}"
    if graf_on
    else '\thandle /p/grafana* {\n\t\trespond "Grafana disabled (ENABLE_GRAFANA=false)" 404\n\t}'
)

# Tailscale Serve terminates TLS on 100.x:443, then HTTP → 127.0.0.1:8088 (loopback-only Caddy).
# Site MUST be http:// (no tls) — otherwise Caddy 308→https loops through Serve.
block = f"""{start}
http://{ts_dns}:8088 {{
\t# no basic_auth — Tailscale ACL + loopback isolation; Serve = HTTPS to phone
{status_block}
{logs_block}
\thandle /p/dns* {{
\t\turi strip_prefix /p/dns
\t\treverse_proxy {pi_ip}:{agh_port} {{
\t\t\theader_down Location / /p/dns/
\t\t}}
\t}}
{devices_block}
{grafana_block}
\thandle {{
\t\treverse_proxy glance:8080
\t}}
}}
{end}
"""
if start in text:
    pre, rest = text.split(start, 1)
    _, post = rest.split(end, 1)
    text = pre.rstrip() + "\n\n" + block + post.lstrip()
else:
    text = text.rstrip() + "\n\n" + block + "\n"
check = subprocess.run(["docker", "exec", "-i", "caddy", "caddy", "validate", "--adapter", "caddyfile", "--config", "-"],
                       input=text, text=True, capture_output=True, timeout=20)
if check.returncode:
    sys.exit("Caddy validation failed; keeping the previous configuration")
path.write_text(text)
Path(marker).write_text(f"{ts_dns}\n")
print(f"[tailscale-serve] Caddy blogu guncellendi: {ts_dns}")
PY
else
  log "HATA: Caddyfile yok"
  exit 1
fi
mkdir -p /var/lib/pi-gateway 2>/dev/null || sudo mkdir -p /var/lib/pi-gateway
sudo chown "${STATE_OWNER}:${STATE_OWNER}" /var/lib/pi-gateway 2>/dev/null || true
echo "https://${TS_DNS}" | sudo tee /var/lib/pi-gateway/tailscale-panel-url >/dev/null 2>&1 || true
bash "$SCRIPT_DIR/setup-caddy-lan-ip.sh"

# Caddy binds loopback :8088 for Serve — Serve terminates TLS, proxies HTTP locally (LAN cannot spoof)
serve_target="http://127.0.0.1:8088"
log "tailscale serve -> ${serve_target} (Caddy http://MagicDNS, TLS=Serve)"
if ! sudo tailscale serve --bg "$serve_target" 2>&1; then
  # A global reset would also remove the Spider and Vaultwarden handlers.
  log "HATA: Tailscale Serve baslatilamadi; mevcut yonlendirmeler sifirlanmadi"
  exit 1
fi
# Smoke via Tailscale IP (MagicDNS may not resolve on Pi itself)
ts_ip="$(tailscale ip -4 2>/dev/null | head -1 || true)"
code="000"
if [[ -n "$ts_ip" ]]; then
  code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 8 \
    --resolve "${TS_DNS}:443:${ts_ip}" "https://${TS_DNS}/" 2>/dev/null || echo 000)"
fi
case "$code" in
  200) log "Serve smoke OK (HTTP ${code})" ;;
  *) log "WARN: Serve smoke https://${TS_DNS}/ -> HTTP ${code}" ;;
esac
# Spider panel (/panel): preserve /panel prefix so redirects & spider-web.js resolve cleanly
if grep -qE ":${SPIDER_PANEL_PORT}\b" < <(ss -lnt 2>/dev/null || true) || grep -q '127.0.0.1:'"${SPIDER_PANEL_PORT}" <<<"$prev_serve"; then
  log "Spider Serve -> https://${TS_DNS}/panel/ (http://127.0.0.1:${SPIDER_PANEL_PORT}/panel)"
  sudo tailscale serve --bg --set-path /panel "http://127.0.0.1:${SPIDER_PANEL_PORT}/panel" >/dev/null 2>&1 \
    || log "WARN: Spider Tailscale Serve guncellenemedi"
fi
serve_port_toggle() {
  local enabled="$1" label="$2" ts_port="$3" local_port="$4" probe_path="${5:-/}"
  if [[ "$enabled" == "true" ]]; then
    local target="http://127.0.0.1:${local_port}"
    log "${label} Serve -> https://${TS_DNS}:${ts_port} (${target})"
    if sudo tailscale serve --bg --https="${ts_port}" "${target}" 2>&1; then
      local scode="000"
      if [[ -n "$ts_ip" ]]; then
        scode="$(curl -s -o /dev/null -w '%{http_code}' --max-time 8 \
          --resolve "${TS_DNS}:${ts_port}:${ts_ip}" "https://${TS_DNS}:${ts_port}${probe_path}" 2>/dev/null || echo 000)"
      fi
      case "$scode" in
        200|301|302|307|401) log "${label} Serve smoke OK (HTTP ${scode})" ;;
        *) log "WARN: ${label} Serve smoke https://${TS_DNS}:${ts_port}${probe_path} -> HTTP ${scode}" ;;
      esac
    else
      log "HATA: ${label} Tailscale Serve baslatilamadi (port ${ts_port})"
      return 1
    fi
  elif grep -Fxq -- "$ts_port" <<<"$managed_ports"; then
    sudo tailscale serve --https="${ts_port}" off >/dev/null
    log "${label} Serve kapatildi (port ${ts_port})"
  fi
}
serve_port_toggle "${ENABLE_VAULTWARDEN:-false}" "Vaultwarden" "${VAULTWARDEN_TS_PORT:-8443}" "${VAULTWARDEN_PORT:-8222}" "/alive"
serve_port_toggle "${ENABLE_GATUS:-true}" "Gatus" "${GATUS_TS_PORT}" "${GATUS_PORT}" "/"
serve_port_toggle "${ENABLE_GRAFANA:-false}" "Grafana" "${GRAFANA_TS_PORT}" "${GRAFANA_PORT}" "/api/health"
serve_port_toggle "${ENABLE_DOZZLE:-false}" "Dozzle" "${DOZZLE_TS_PORT}" "${DOZZLE_PORT}" "/"
log "Tamamlandi — uzaktan: https://${TS_DNS}/"
