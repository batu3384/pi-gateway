#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../lib/common.sh
source "$SCRIPT_DIR/../lib/common.sh"
load_env

require_cmd envsubst python3
if [[ "${ENABLE_GRAFANA:-false}" == "true" && "${ENABLE_MONITORING:-true}" != "true" ]]; then
  die "ENABLE_GRAFANA=true requires ENABLE_MONITORING=true (VictoriaMetrics + node-exporter)"
fi

[[ -n "${AGH_ADMIN_PASSWORD:-}" ]] || die "AGH_ADMIN_PASSWORD must be set in .env"
[[ -n "${AGH_ADMIN_USER:-}" ]] || die "AGH_ADMIN_USER must be set in .env"

if [[ -z "${PI_STATIC_IP:-}" || -z "${LAN_GATEWAY:-}" || -z "${LAN_SUBNET_CIDR:-}" ]]; then
  die "Missing network vars. Run: ./scripts/mac/discover-remote.sh"
fi
[[ -n "${PI_IPV6_ULA:-}" ]] || die "PI_IPV6_ULA gerekli (ornek: fd7b:7069:6777::53) — IPv6 DNS sabiti"
# dhcpcd /64 host kismi
PI_IPV6_ULA="${PI_IPV6_ULA%%/*}"

export AGH_ADMIN_USER ADGUARD_WEB_PORT="${ADGUARD_WEB_PORT:-8080}" DOZZLE_PORT="${DOZZLE_PORT:-9999}"
export ADGUARD_FILTER_PROFILE="${ADGUARD_FILTER_PROFILE:-balanced}"
export NETALERTX_PORT="${NETALERTX_PORT:-20211}"
export PI_STATIC_IP LAN_DOMAIN="${LAN_DOMAIN:-home}" PI_INTERFACE="${PI_INTERFACE:-eth0}"
export PI_IPV6_ULA LAN_PREFIX="${LAN_PREFIX:-24}" LAN_GATEWAY
if [[ "${ENABLE_TLS:-true}" == "true" ]]; then
  export PANEL_PROTOCOL=https
else
  export PANEL_PROTOCOL=http
fi

HASH="$(generate_password_hash "$AGH_ADMIN_USER" "$AGH_ADMIN_PASSWORD")"

mkdir -p "$PROJECT_DIR/config/adguard" "$PROJECT_DIR/config/caddy" "$PROJECT_DIR/config/glance" "$PROJECT_DIR/config/gatus"

envsubst '${AGH_ADMIN_USER} ${ADGUARD_WEB_PORT} ${PI_STATIC_IP} ${LAN_DOMAIN} ${PI_INTERFACE}' \
  < "$PROJECT_DIR/config/adguard/AdGuardHome.yaml.template" \
  > "$PROJECT_DIR/config/adguard/AdGuardHome.yaml"

sed -i.bak "s|__PASSWORD_HASH__|$HASH|" "$PROJECT_DIR/config/adguard/AdGuardHome.yaml"
rm -f "$PROJECT_DIR/config/adguard/AdGuardHome.yaml.bak"

python3 - "$PROJECT_DIR/config/adguard/AdGuardHome.yaml" \
  "$PROJECT_DIR/config/adguard/filter-lists.json" \
  "$PROJECT_DIR/config/adguard" \
  "$ADGUARD_FILTER_PROFILE" <<'PY'
import json, sys
from pathlib import Path

yaml_path = Path(sys.argv[1])
manifest_path = Path(sys.argv[2])
rules_dir = Path(sys.argv[3])
profile = sys.argv[4]

data = json.loads(manifest_path.read_text())
profiles = data.get("profiles", {})
if profile not in profiles:
    sys.exit(f"filter-lists.json: bilinmeyen profil {profile!r}")

filter_lines = []
for idx, (name, url) in enumerate(profiles[profile], 1):
    filter_lines.append("  - enabled: true")
    filter_lines.append(f"    url: {url}")
    filter_lines.append(f"    name: {name}")
    filter_lines.append(f"    id: {idx}")
filters_block = "\n".join(filter_lines)

rules = []
for fname in ("user-rules.txt", "user-rules.local.txt"):
    path = rules_dir / fname
    if not path.is_file():
        continue
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            rules.append("  - " + json.dumps(line))
rules_block = "\n".join(rules) if rules else "  []"

text = yaml_path.read_text()
if "__FILTER_LISTS_YAML__" not in text:
    sys.exit("AdGuardHome.yaml missing __FILTER_LISTS_YAML__ marker")
if "__USER_RULES_YAML__" not in text:
    sys.exit("AdGuardHome.yaml missing __USER_RULES_YAML__ marker")
text = text.replace("__FILTER_LISTS_YAML__", filters_block)
text = text.replace("__USER_RULES_YAML__", rules_block)
yaml_path.write_text(text)
PY

if [[ "${NETWORK_MODE:-router-dns}" == "adguard-dhcp" ]]; then
  [[ -n "${DHCP_RANGE_START:-}" && -n "${DHCP_RANGE_END:-}" && -n "${LAN_SUBNET_MASK:-}" ]] \
    || die "DHCP mode requires DHCP_RANGE_* and LAN_SUBNET_MASK"
  DHCP_BLOCK="dhcp:
  enabled: true
  interface_name: ${PI_INTERFACE}
  dhcpv4:
    gateway_ip: ${LAN_GATEWAY}
    subnet_mask: ${LAN_SUBNET_MASK}
    range_start: ${DHCP_RANGE_START}
    range_end: ${DHCP_RANGE_END}
    lease_duration: 86400"
else
  DHCP_BLOCK="dhcp:
  enabled: false"
fi

python3 - "$PROJECT_DIR/config/adguard/AdGuardHome.yaml" "$DHCP_BLOCK" <<'PY'
from pathlib import Path
import sys
path = Path(sys.argv[1])
block = sys.argv[2]
text = path.read_text()
path.write_text(text.replace("__DHCP_BLOCK__", block))
PY

if [[ "${ENABLE_CADDY:-true}" == "true" ]]; then
  caddy_tpl="$PROJECT_DIR/config/caddy/Caddyfile.template"
  if [[ "${ENABLE_TLS:-true}" == "true" ]]; then
    caddy_tpl="$PROJECT_DIR/config/caddy/Caddyfile.tls.template"
    [[ -f "$PROJECT_DIR/config/caddy/certs/${LAN_DOMAIN}.pem" ]] \
      || die "ENABLE_TLS=true but certs missing — run: make tls-certs"
    log "Caddy: HTTPS (mkcert)"
  else
    log "Caddy: HTTP (LAN) — WEAK_TLS_OK gerekli (validate)"
  fi

  # Admin panels are protected by Caddy basic_auth.
  CADDY_AUTH_USER="${CADDY_AUTH_USER:-${AGH_ADMIN_USER:-admin}}"
  CADDY_AUTH_PASSWORD="${CADDY_AUTH_PASSWORD:-${AGH_ADMIN_PASSWORD:-}}"
  [[ -n "$CADDY_AUTH_PASSWORD" ]] || die "CADDY_AUTH_PASSWORD veya AGH_ADMIN_PASSWORD gerekli (Caddy basic_auth)"
  case "$CADDY_AUTH_PASSWORD" in
    CHANGE_ME*|Degistir*|changeme*|password|admin) die "Caddy sifresi varsayilan/placeholder — .env degistir" ;;
  esac
  CADDY_AUTH_HASH="$(generate_password_hash "$CADDY_AUTH_USER" "$CADDY_AUTH_PASSWORD")"
  # htpasswd -nbB ciktisi $2y$... — Caddy basic_auth bcrypt kabul eder
  AUTH_BLOCK="$(printf 'basic_auth {\n\t%s %s\n  }' "$CADDY_AUTH_USER" "$CADDY_AUTH_HASH")"

  python3 - "$caddy_tpl" "$PROJECT_DIR/config/caddy/Caddyfile" "$LAN_DOMAIN" "$ADGUARD_WEB_PORT" "$PI_STATIC_IP" "$AUTH_BLOCK" "${NETALERTX_PORT:-20211}" "$PROJECT_DIR/scripts/lib/caddy-prometheus-probes.py" <<'PY'
from pathlib import Path
import os
import runpy
import sys
src, dst, domain, port, ip, auth, netalert_port, policy_script = sys.argv[1:]
text = Path(src).read_text()
text = (text
  .replace("__LAN_DOMAIN__", domain)
  .replace("__ADGUARD_WEB_PORT__", port)
  .replace("__PI_STATIC_IP__", ip)
  .replace("__NETALERTX_PORT__", netalert_port)
  .replace("__CADDY_BASIC_AUTH__", auth))
caddyfile = Path(dst)
policy = runpy.run_path(policy_script)
text = policy["filter_panel_sites"](text, domain, os.environ)
if Path(src).name == "Caddyfile.tls.template" and domain == "home":
    text = policy["add_probe_policy"](text, caddyfile.with_name(policy["ACCOUNT_FILE"]))
caddyfile.write_text(text)
PY
fi

# Glance dashboard
export LAN_DOMAIN ADGUARD_WEB_PORT NETALERTX_PORT PANEL_PROTOCOL
envsubst '${LAN_DOMAIN} ${ADGUARD_WEB_PORT} ${NETALERTX_PORT} ${PANEL_PROTOCOL}' \
  < "$PROJECT_DIR/config/glance/glance.yml.template" \
  > "$PROJECT_DIR/config/glance/glance.yml"
ENABLE_GATUS="${ENABLE_GATUS:-true}" \
ENABLE_DOZZLE="${ENABLE_DOZZLE:-false}" \
ENABLE_GRAFANA="${ENABLE_GRAFANA:-false}" \
ENABLE_NETALERTX="${ENABLE_NETALERTX:-false}" \
python3 - "$PROJECT_DIR/config/glance/glance.yml" <<'PY'
import os, sys
from pathlib import Path
path = Path(sys.argv[1])
lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
disabled = []
if os.environ["ENABLE_GATUS"] != "true":
    disabled.extend(["Gatus", "/p/status/"])
if os.environ["ENABLE_DOZZLE"] != "true":
    disabled.extend(["Dozzle", "/p/logs/"])
if os.environ["ENABLE_GRAFANA"] != "true":
    disabled.extend(["Grafana", "/p/grafana/"])
if os.environ["ENABLE_NETALERTX"] != "true":
    disabled.extend(["NetAlertX", "Ağ Cihazları", "/p/devices/"])
if disabled:
    out, skip_indent = [], None
    for line in lines:
        stripped = line.lstrip()
        indent = len(line) - len(stripped)
        if skip_indent is not None:
            if stripped and indent <= skip_indent and not stripped.startswith("- "):
                skip_indent = None
            elif stripped.startswith("- ") and indent <= skip_indent:
                skip_indent = None
            else:
                continue
        if stripped.startswith("- title:") and any(d in stripped for d in disabled):
            skip_indent = indent
            continue
        out.append(line)
    path.write_text("".join(out), encoding="utf-8")
PY

# Gatus status and SLO panel. Push tokens come from .env (make secrets); render never writes .env.
if [[ "${ENABLE_GATUS:-true}" == "true" ]]; then
  for key in GATUS_PUSH_TOKEN_STORAGE GATUS_PUSH_TOKEN_OFFSITE GATUS_PUSH_TOKEN_DRILL; do
    if [[ -z "${!key:-}" ]]; then
      [[ "${CI:-}" == "true" ]] || die "$key missing in .env — run: make secrets"
      printf -v "$key" '%s' "$(openssl rand -hex 16)"  # CI: ephemeral
    fi
    export "${key?}"
  done
  export PI_STATIC_IP
  envsubst '${LAN_DOMAIN} ${PI_STATIC_IP} ${ADGUARD_WEB_PORT} ${NETALERTX_PORT} ${GATUS_PUSH_TOKEN_STORAGE} ${GATUS_PUSH_TOKEN_OFFSITE} ${GATUS_PUSH_TOKEN_DRILL}' \
    < "$PROJECT_DIR/config/gatus/config.yaml.template" \
    > "$PROJECT_DIR/config/gatus/config.yaml"
  ENABLE_DOZZLE="${ENABLE_DOZZLE:-false}" \
  ENABLE_GRAFANA="${ENABLE_GRAFANA:-false}" \
  ENABLE_NETALERTX="${ENABLE_NETALERTX:-false}" \
  ENABLE_MONITORING="${ENABLE_MONITORING:-true}" \
  python3 - "$PROJECT_DIR/config/gatus/config.yaml" <<'PY'
import os, re, sys
from pathlib import Path
path = Path(sys.argv[1])
text = path.read_text(encoding="utf-8")
disabled = set()
if os.environ["ENABLE_DOZZLE"] != "true":
    disabled.add("Dozzle")
if os.environ["ENABLE_GRAFANA"] != "true":
    disabled.add("Grafana")
if os.environ["ENABLE_NETALERTX"] != "true":
    disabled.add("NetAlertX")
if os.environ["ENABLE_MONITORING"] != "true":
    disabled.update({"VictoriaMetrics", "node-exporter"})
if disabled:
    lines = text.splitlines(keepends=True)
    out, skip = [], False
    for line in lines:
        m = re.match(r"^  - name:\s*(.+?)\s*$", line)
        if m:
            skip = m.group(1) in disabled
        if not skip:
            out.append(line)
    path.write_text("".join(out), encoding="utf-8")
PY
  chmod 600 "$PROJECT_DIR/config/gatus/config.yaml" 2>/dev/null || true
  log "Rendered Gatus config (ENABLE_GATUS=true)"
fi

envsubst '${PI_STATIC_IP} ${LAN_PREFIX} ${LAN_GATEWAY} ${PI_INTERFACE} ${PI_IPV6_ULA}' \
  < "$PROJECT_DIR/host/dhcpcd/pi-gateway.conf.template" \
  > "$PROJECT_DIR/host/dhcpcd/pi-gateway.conf"

log "Rendered configs for PI_STATIC_IP=$PI_STATIC_IP mode=${NETWORK_MODE:-router-dns}"
