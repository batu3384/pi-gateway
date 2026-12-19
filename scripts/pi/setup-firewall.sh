#!/usr/bin/env bash
# UFW — Pi Gateway host guvenligi (SSH ban = CrowdSec, fail2ban yok)
set -euo pipefail
REMOTE_DIR="${REMOTE_DIR:-/home/${USER}/pi-gateway}"
LAN_SUBNET="${LAN_SUBNET_CIDR:-192.168.1.0/24}"
ENABLE_UFW="${ENABLE_UFW:-true}"
# full = tum admin portlari LAN | caddy-only = 80/443 disinda dogrudan port yok
UFW_ADMIN_EXPOSURE="${UFW_ADMIN_EXPOSURE:-caddy-only}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../lib/env-file.sh
source "$SCRIPT_DIR/../lib/env-file.sh"
read_remote_dotenv || { echo "[firewall] HATA: .env dotenv parser hatasi" >&2; exit 1; }
LAN_SUBNET="${LAN_SUBNET_CIDR:-$LAN_SUBNET}"
ENABLE_UFW="${ENABLE_UFW:-true}"
UFW_ADMIN_EXPOSURE="${UFW_ADMIN_EXPOSURE:-caddy-only}"
log() { echo "[firewall] $*"; }

python3 - "$LAN_SUBNET" "${LAN_IPV6_CIDR:-}" "${PI_IPV6_ULA:-}" <<'PY'
import ipaddress
import sys

lan, lan6, ula = sys.argv[1:]
if ipaddress.ip_network(lan, strict=False).version != 4:
    raise SystemExit("LAN_SUBNET_CIDR IPv4 olmali")
for value in (lan6, ula):
    if value and ipaddress.ip_interface(value).version != 6:
        raise SystemExit("IPv6 firewall CIDR gecersiz")
PY

pkg_on_path() {
  command -v "$1" >/dev/null 2>&1 || [[ -x "/usr/sbin/$1" ]]
}
install_packages() {
  if pkg_on_path ufw; then
    return 0
  fi
  log "Paketler kuruluyor (ufw)..."
  sudo systemctl stop packagekit packagekit.service 2>/dev/null || true
  sudo systemctl stop unattended-upgrades 2>/dev/null || true
  if ! timeout 180 sudo apt-get update -qq; then
    log "HATA: apt-get update timeout — packagekit kapali mi?"
    return 1
  fi
  sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq ufw
}
# Eski kurulumlardan fail2ban kalintisi — CrowdSec tek SSH bekci
purge_fail2ban_leftover() {
  sudo systemctl disable --now fail2ban 2>/dev/null || true
  sudo rm -f /etc/fail2ban/jail.d/pi-gateway.local 2>/dev/null || true
  if grep -q '^ii' < <(dpkg -l fail2ban 2>/dev/null); then
    log "fail2ban kaldiriliyor (CrowdSec yeterli)"
    sudo DEBIAN_FRONTEND=noninteractive apt-get purge -y -qq fail2ban 2>/dev/null || true
  fi
}
tailscale_connected() {
  command -v tailscale >/dev/null 2>&1 || return 1
  tailscale status --json 2>/dev/null | python3 -c \
    "import json,sys; d=json.load(sys.stdin); sys.exit(0 if d.get('BackendState')=='Running' else 1)" 2>/dev/null
}
# Reconcile without a window in which DNS/SSH are closed (see scripts/lib/ufw-reconcile.py).
ufw_reconcile() {
  sudo python3 "$SCRIPT_DIR/../lib/ufw-reconcile.py" "$1"
}
tailscale_advertises_lan() {
  command -v tailscale >/dev/null 2>&1 || return 1
  tailscale status --json 2>/dev/null | python3 -c \
    "import json,sys; d=json.load(sys.stdin); ips=(d.get('Self') or {}).get('AllowedIPs') or []; sys.exit(0 if sys.argv[1] in ips else 1)" \
    "$LAN_SUBNET" 2>/dev/null
}
setup_ufw() {
  [[ "$ENABLE_UFW" == "true" ]] || { log "UFW atlandi (ENABLE_UFW=false)"; return 0; }
  log "UFW yapilandiriliyor (LAN: $LAN_SUBNET, mod: $UFW_ADMIN_EXPOSURE)"
  # "ufw default" reloads the whole ruleset (a DNS gap per call); only change what differs.
  local defaults
  defaults="$(sudo ufw status verbose 2>/dev/null | sed -n 's/^Default: //p')"
  [[ "$defaults" == *"deny (incoming)"* ]] || sudo ufw default deny incoming
  [[ "$defaults" == *"allow (outgoing)"* ]] || sudo ufw default allow outgoing
  [[ "$defaults" == *"deny (routed)"* ]] || sudo ufw default deny routed
  ufw_reconcile mark
  sudo ufw allow from "$LAN_SUBNET" to any port 22 proto tcp comment 'pi-gateway ssh'
  sudo ufw allow from "$LAN_SUBNET" to any port 53 proto tcp comment 'pi-gateway dns'
  sudo ufw allow from "$LAN_SUBNET" to any port 53 proto udp comment 'pi-gateway dns'
  # IPv6 DNS (ULA + istege bagli GUA LAN prefix + eth0 IPv6 GUA rotasyon korumasi)
  ula_net=""
  if [[ -n "${PI_IPV6_ULA:-}" ]]; then
    ula_net="$(python3 -c "import ipaddress,sys; a=ipaddress.ip_interface(sys.argv[1] if '/' in sys.argv[1] else sys.argv[1]+'/64'); print(a.network)" "${PI_IPV6_ULA}" 2>/dev/null || true)"
    if [[ -n "$ula_net" ]]; then
      sudo ufw allow from "$ula_net" to any port 53 proto tcp comment 'pi-gateway dns6'
      sudo ufw allow from "$ula_net" to any port 53 proto udp comment 'pi-gateway dns6'
      sudo ufw reject from "$ula_net" to any port 853 proto tcp comment 'pi-gateway dot-reject'
      sudo ufw reject from "$ula_net" to any port 853 proto udp comment 'pi-gateway dot-reject'
      log "IPv6 DNS ULA: $ula_net"
    fi
  fi
  if [[ -n "${LAN_IPV6_CIDR:-}" ]]; then
    sudo ufw allow from "$LAN_IPV6_CIDR" to any port 53 proto tcp comment 'pi-gateway dns6'
    sudo ufw allow from "$LAN_IPV6_CIDR" to any port 53 proto udp comment 'pi-gateway dns6'
    sudo ufw reject from "$LAN_IPV6_CIDR" to any port 853 proto tcp comment 'pi-gateway dot-reject'
    sudo ufw reject from "$LAN_IPV6_CIDR" to any port 853 proto udp comment 'pi-gateway dot-reject'
    log "IPv6 DNS LAN: $LAN_IPV6_CIDR"
  else
    # Only the LAN's current global /64(s) — not all of 2000::/3. Prefix rotation is
    # followed by pi-gateway-dns6-firewall.timer (rules added before stale ones go).
    REMOTE_DIR="$REMOTE_DIR" bash "$SCRIPT_DIR/sync-ipv6-dns-firewall.sh" \
      || log "WARN: IPv6 GUA DNS rules not synced"
  fi
  sudo ufw allow from fe80::/10 to any port 53 proto udp comment 'pi-gateway dns6'
  sudo ufw allow from fe80::/10 to any port 53 proto tcp comment 'pi-gateway dns6'
  sudo ufw reject from fe80::/10 to any port 853 proto tcp comment 'pi-gateway dot-reject'
  sudo ufw reject from fe80::/10 to any port 853 proto udp comment 'pi-gateway dot-reject'
  # Android Private/Opportunistic DoT (:853) 15s SYN stall + [UFW BLOCK] log asinmasini aninda RST ile kes
  sudo ufw reject from "$LAN_SUBNET" to any port 853 proto tcp comment 'pi-gateway dot-reject'
  sudo ufw reject from "$LAN_SUBNET" to any port 853 proto udp comment 'pi-gateway dot-reject'
  # DHCP DISCOVER 0.0.0.0:68 → :67 broadcast; from LAN_SUBNET eşleşmez
  if [[ "${NETWORK_MODE:-router-dns}" == "adguard-dhcp" ]]; then
    sudo ufw allow in on "${PI_INTERFACE:-eth0}" proto udp to any port 67 comment 'pi-gateway dhcp'
    log "DHCP UDP/67 ${PI_INTERFACE:-eth0} (adguard-dhcp)"
  fi
  if [[ "$UFW_ADMIN_EXPOSURE" == "caddy-only" ]]; then
    log "Admin modu: caddy-only (paneller yalnizca *.home / Tailscale uzerinden 80/443)"
    for port in 80 443; do
      sudo ufw allow from "$LAN_SUBNET" to any port "$port" proto tcp comment "pi-gateway $port"
    done
    sudo ufw allow from "$LAN_SUBNET" to any port 443 proto udp comment "pi-gateway 443-udp"
  else
    lan_ports=(80 443 3040 5678 "${ADGUARD_WEB_PORT:-8080}")
    [[ "${ENABLE_GATUS:-true}" == "true" ]] && lan_ports+=("${GATUS_PORT:-3001}")
    [[ "${ENABLE_GRAFANA:-false}" == "true" ]] && lan_ports+=("${GRAFANA_PORT:-3030}")
    [[ "${ENABLE_DOZZLE:-false}" == "true" ]] && lan_ports+=("${DOZZLE_PORT:-9999}")
    for port in "${lan_ports[@]}"; do
      sudo ufw allow from "$LAN_SUBNET" to any port "$port" proto tcp comment "pi-gateway $port"
    done
    sudo ufw allow from "$LAN_SUBNET" to any port 443 proto udp comment "pi-gateway 443-udp"
  fi
  # REMOVED: syncthing 22000 / forgejo 3002 — TCP RST ile eski istemci SYN log spam'ini kes
  sudo ufw reject from "$LAN_SUBNET" to any port 22000 proto tcp comment 'pi-gateway syncthing-reject'
  # GraphQL 20214 Caddy kullanmaz. compose subnet olmasa da eski kurali sil.
  # AdGuard/NetAlertX/node-exporter host portlari yalniz compose_default kopru alt agina acilir
  adguard_port="${ADGUARD_WEB_PORT:-8080}"
  compose_subnet="$(docker network inspect compose_default -f '{{range .IPAM.Config}}{{.Subnet}}{{end}}' 2>/dev/null || true)"
  if [[ -n "$compose_subnet" ]]; then
    sudo ufw allow from "$compose_subnet" to any port "$adguard_port" proto tcp comment 'pi-gateway docker-adguard'
    sudo ufw allow from "$compose_subnet" to any port 9100 proto tcp comment 'pi-gateway docker-node-exporter'
    # Gatus DNS probes query AdGuard on the host from the compose bridge.
    sudo ufw allow from "$compose_subnet" to any port 53 proto udp comment 'pi-gateway docker-dns'
    sudo ufw allow from "$compose_subnet" to any port 53 proto tcp comment 'pi-gateway docker-dns'
    if [[ "${ENABLE_NETALERTX:-false}" == "true" ]]; then
      netalert_port="${NETALERTX_PORT:-20211}"
      sudo ufw allow from "$compose_subnet" to any port "$netalert_port" proto tcp comment 'pi-gateway docker-netalertx'
    fi
  else
    log "WARN: compose_default subnet yok — docker0 fallback 172.17.0.0/16"
    sudo ufw allow from 172.17.0.0/16 to any port "$adguard_port" proto tcp comment 'pi-gateway docker0-adguard-fallback'
    sudo ufw allow from 172.17.0.0/16 to any port 9100 proto tcp comment 'pi-gateway docker0-node-exporter-fallback'
    sudo ufw allow from 172.17.0.0/16 to any port 53 proto udp comment 'pi-gateway docker0-dns-fallback'
    sudo ufw allow from 172.17.0.0/16 to any port 53 proto tcp comment 'pi-gateway docker0-dns-fallback'
    if [[ "${ENABLE_NETALERTX:-false}" == "true" ]]; then
      sudo ufw allow from 172.17.0.0/16 to any port "${NETALERTX_PORT:-20211}" proto tcp comment 'pi-gateway docker0-netalertx-fallback'
    fi
  fi
  if tailscale_connected || ip link show tailscale0 >/dev/null 2>&1; then
    for port in 22 80 443 8088; do
      sudo ufw allow in on tailscale0 to any port "$port" proto tcp comment "pi-gateway tailscale-$port"
    done
    if [[ "${ENABLE_VAULTWARDEN:-false}" == "true" ]]; then
      vw_ts_port="${VAULTWARDEN_TS_PORT:-8443}"
      sudo ufw allow in on tailscale0 to any port "$vw_ts_port" proto tcp comment "pi-gateway tailscale-vaultwarden"
    fi
    if [[ "${ENABLE_GATUS:-true}" == "true" ]]; then
      sudo ufw allow in on tailscale0 to any port "${GATUS_TS_PORT:-8444}" proto tcp comment "pi-gateway tailscale-gatus"
    fi
    if [[ "${ENABLE_GRAFANA:-false}" == "true" ]]; then
      sudo ufw allow in on tailscale0 to any port "${GRAFANA_TS_PORT:-8445}" proto tcp comment "pi-gateway tailscale-grafana"
    fi
    if [[ "${ENABLE_DOZZLE:-false}" == "true" ]]; then
      sudo ufw allow in on tailscale0 to any port "${DOZZLE_TS_PORT:-8446}" proto tcp comment "pi-gateway tailscale-dozzle"
    fi
    sudo ufw allow in on tailscale0 to any port 443 proto udp comment "pi-gateway tailscale-443-udp"
    # DNS UDP asil; 53'u TCP dongusune ekleme. Global NS = Pi 100.x (LAN :53 kurali 100.x kaynagi tutmaz).
    sudo ufw allow in on tailscale0 to any port 53 proto udp comment 'pi-gateway tailscale-53'
    sudo ufw allow in on tailscale0 to any port 53 proto tcp comment 'pi-gateway tailscale-53'
    if tailscale_advertises_lan; then
      sudo ufw route allow in on tailscale0 out on "${PI_INTERFACE:-eth0}" to "$LAN_SUBNET" \
        port 53 proto udp comment 'pi-gateway ts-subnet-dns-udp'
      sudo ufw route allow in on tailscale0 out on "${PI_INTERFACE:-eth0}" to "$LAN_SUBNET" \
        port 53 proto tcp comment 'pi-gateway ts-subnet-dns-tcp'
      sudo ufw route allow in on tailscale0 out on "${PI_INTERFACE:-eth0}" to "$LAN_SUBNET" \
        port 80 proto tcp comment 'pi-gateway ts-subnet-http'
      sudo ufw route allow in on tailscale0 out on "${PI_INTERFACE:-eth0}" to "$LAN_SUBNET" \
        port 443 proto tcp comment 'pi-gateway ts-subnet-https'
      log "Tailscale subnet route kurallari korundu (${LAN_SUBNET})"
    fi
    if [[ "${TS_PANEL_DIRECT_PORTS:-false}" == "true" && -f "${TAILSCALE_ACL_APPLIED_MARKER:-/var/lib/pi-gateway/tailscale-acl-applied}" ]]; then
      ts_ports=(3040 "$adguard_port")
      [[ "${ENABLE_GATUS:-true}" == "true" ]] && ts_ports+=("${GATUS_PORT:-3001}")
      [[ "${ENABLE_DOZZLE:-false}" == "true" ]] && ts_ports+=("${DOZZLE_PORT:-9999}")
      [[ "${ENABLE_GRAFANA:-false}" == "true" ]] && ts_ports+=("${GRAFANA_PORT:-3030}")
      for port in "${ts_ports[@]}"; do
        sudo ufw allow in on tailscale0 to any port "$port" proto tcp comment "pi-gateway tailscale-$port"
      done
      if [[ "${ENABLE_NETALERTX:-false}" == "true" ]]; then
        sudo ufw allow in on tailscale0 to any port "${NETALERTX_PORT:-20211}" proto tcp comment 'pi-gateway tailscale-20211'
      fi
      log "Tailscale bagli — :53 UDP+TCP + :22/80/443/8088 + TS_PANEL TCP"
    else
      log "Tailscale bagli — tailscale0: 22/80/443/8088/53 (TS_PANEL kapali)"
    fi
  else
    log "Tailscale arayuzu yok — tailscale0 kurali eklenmedi"
  fi
  ufw_reconcile sweep
  grep -q '^Status: active' < <(sudo ufw status) || sudo ufw --force enable
  sudo ufw status numbered
  log "UFW aktif"
}
main() {
  install_packages
  purge_fail2ban_leftover
  setup_ufw
  log "Tamamlandi"
}
main "$@"
