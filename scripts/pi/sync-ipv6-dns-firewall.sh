#!/usr/bin/env bash
# Allow IPv6 DNS only from the LAN's current global /64 prefix(es) on the LAN
# interface, instead of all of 2000::/3 (which would leave :53 open to the IPv6
# internet whenever the modem passes inbound traffic). ISP prefix rotation is
# followed by pi-gateway-dns6-firewall.timer; new rules are added before stale
# ones are removed, so there is no window without a rule.
set -euo pipefail
export LC_ALL=C.UTF-8
REMOTE_DIR="${REMOTE_DIR:-/home/${SUDO_USER:-${USER}}/pi-gateway}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../lib/env-file.sh
source "$SCRIPT_DIR/../lib/env-file.sh"
read_remote_dotenv || true
IFACE="${PI_INTERFACE:-eth0}"
COMMENT="pi-gateway dns6-gua"
DOT_COMMENT="pi-gateway dns6-gua-dot"
log() { echo "[dns6-firewall] $*"; }
ufw_cmd() { if [[ "${EUID}" -eq 0 ]]; then ufw "$@"; else sudo -n ufw "$@"; fi; }

command -v ufw >/dev/null 2>&1 || { log "ufw missing — skipped"; exit 0; }
status="$(ufw_cmd status 2>/dev/null || true)"
grep -q '^Status: active' <<<"$status" || { log "ufw inactive — skipped"; exit 0; }
publish_prefixes() {
  local destination=/run/pi-gateway-dns6-prefixes tmp
  if [[ "$EUID" != 0 ]]; then
    # The root timer publishes the list; an operator's manual firewall run need not write it.
    return 0
  fi
  mkdir -p "$(dirname "$destination")"
  tmp="$(mktemp "${destination}.XXXXXX")"
  printf '%s\n' "$@" >"$tmp"
  chmod 644 "$tmp"
  mv -f -- "$tmp" "$destination"
}

if [[ -n "${LAN_IPV6_CIDR:-}" ]]; then
  publish_prefixes "$LAN_IPV6_CIDR"
  log "LAN_IPV6_CIDR set — static rules (setup-firewall.sh)"
  exit 0
fi

# Wanted: global /64s configured on the LAN interface. Present: networks of our rules.
mapfile -t want < <(ip -6 -o addr show dev "$IFACE" scope global 2>/dev/null \
  | awk '{print $4}' | python3 -c '
import ipaddress, sys
nets = {ipaddress.ip_interface(l.strip()).network for l in sys.stdin if l.strip()}
for n in sorted(nets):
    if n.prefixlen == 64 and n.subnet_of(ipaddress.ip_network("2000::/3")):
        print(n)')
mapfile -t have < <(grep -F "# ${COMMENT}" <<<"$status" | grep -v "${DOT_COMMENT}" \
  | grep -oE '[0-9a-fA-F:]+::?[0-9a-fA-F:]*/[0-9]+' | sort -u)

rules() {  # rules <add|delete> <net>
  local verb="$1" net="$2" proto
  for proto in tcp udp; do
    if [[ "$verb" == add ]]; then
      ufw_cmd allow in on "$IFACE" proto "$proto" from "$net" to any port 53 comment "$COMMENT" >/dev/null
      ufw_cmd reject in on "$IFACE" proto "$proto" from "$net" to any port 853 comment "$DOT_COMMENT" >/dev/null
    else
      ufw_cmd delete allow in on "$IFACE" proto "$proto" from "$net" to any port 53 >/dev/null 2>&1 || true
      ufw_cmd delete reject in on "$IFACE" proto "$proto" from "$net" to any port 853 >/dev/null 2>&1 || true
    fi
  done
}

for net in ${want[@]+"${want[@]}"}; do
  [[ " ${have[*]-} " == *" ${net} "* ]] || { rules add "$net"; log "allow ${net}"; }
done
# Stale prefixes (ISP rotation) and the former interface-wide 2000::/3 rule.
for net in ${have[@]+"${have[@]}"}; do
  [[ " ${want[*]-} " == *" ${net} "* ]] && continue
  rules delete "$net"
  log "removed ${net}"
done
publish_prefixes ${want[@]+"${want[@]}"}
log "IPv6 DNS GUA prefixes: ${want[*]:-none}"
