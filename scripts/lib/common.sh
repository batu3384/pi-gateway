#!/usr/bin/env bash
# shellcheck shell=bash

# Sourced by mac/pi scripts for PROJECT_DIR + helpers
# shellcheck disable=SC2034
PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
for _pg_bin in "/opt/homebrew/bin" "/usr/local/bin" "${HOME:-}/.orbstack/bin"; do
  [[ -d "$_pg_bin" ]] && [[ ":${PATH}:" != *":${_pg_bin}:"* ]] && export PATH="${_pg_bin}:${PATH}"
done
unset _pg_bin

load_env() {
  # shellcheck source=env-file.sh
  source "$(dirname "${BASH_SOURCE[0]}")/env-file.sh"
  read_project_or_example_dotenv || die ".env dotenv parser hatasi"
  # shellcheck source=unified-login.sh
  source "$(dirname "${BASH_SOURCE[0]}")/unified-login.sh"
  apply_unified_login
}

log() { printf '[pi-gateway] %s\n' "$*"; }
die() { log "ERROR: $*"; exit 1; }

default_pi_user() { echo "${PI_USER:-pi}"; }

default_remote_dir() {
  echo "${REMOTE_DIR:-/home/$(default_pi_user)/pi-gateway}"
}

deploy_host() { echo "${PI_DEPLOY_HOST:-${PI_STATIC_IP:-${PI_HOST:-}}}"; }

require_deploy_host() {
  local h
  h="$(deploy_host)"
  [[ -n "$h" ]] || die "PI_STATIC_IP veya PI_HOST gerekli (.env)"
  echo "$h"
}

require_pi_static_ip() {
  [[ -n "${PI_STATIC_IP:-}" ]] || die "PI_STATIC_IP gerekli (.env)"
  echo "$PI_STATIC_IP"
}

require_cmd() {
  local cmd
  for cmd in "$@"; do
    command -v "$cmd" >/dev/null 2>&1 || die "Missing command: $cmd"
  done
}

run_with_timeout() {
  local sec="$1"
  shift
  if command -v timeout >/dev/null 2>&1; then
    timeout "$sec" "$@"
  elif command -v gtimeout >/dev/null 2>&1; then
    gtimeout "$sec" "$@"
  else
    python3 - "$sec" "$@" <<'PY'
import subprocess, sys
sec = float(sys.argv[1])
try:
    sys.exit(subprocess.run(sys.argv[2:], timeout=sec).returncode)
except subprocess.TimeoutExpired:
    sys.exit(124)
PY
  fi
}

cidr_prefix() {
  python3 - "$1" <<'PY'
import ipaddress, sys
print(ipaddress.ip_network(sys.argv[1], strict=False).prefixlen)
PY
}

subnet_mask_from_prefix() {
  python3 - "$1" <<'PY'
import ipaddress, sys
print(ipaddress.ip_network(f"0.0.0.0/{sys.argv[1]}", strict=False).netmask)
PY
}

ip_to_int() {
  python3 - "$1" <<'PY'
import ipaddress, sys
print(int(ipaddress.ip_address(sys.argv[1])))
PY
}

generate_dhcp_range() {
  python3 - "$1" "$2" <<'PY'
import ipaddress, sys
net = ipaddress.ip_network(sys.argv[1], strict=False)
gateway = ipaddress.ip_address(sys.argv[2])
hosts = [h for h in net.hosts() if h != gateway]
if len(hosts) < 20:
    raise SystemExit('Subnet too small for DHCP range')
start = hosts[9] if len(hosts) > 9 else hosts[1]
end = hosts[-10] if len(hosts) > 20 else hosts[-2]
print(f"{start}\n{end}")
PY
}

# Password is passed on stdin (-i), never on the command line.
generate_password_hash() {
  local user="$1" pass="$2" image
  if command -v htpasswd >/dev/null 2>&1; then
    printf '%s\n' "$pass" | htpasswd -niB "$user" | cut -d: -f2-
  elif docker info >/dev/null 2>&1; then
    # shellcheck source=images.sh
    source "$(dirname "${BASH_SOURCE[0]}")/images.sh"
    image="$(pg_compose_image htpasswd)" || die "htpasswd image not found in compose/docker-compose.yml"
    printf '%s\n' "$pass" | docker run --rm -i --network none "$image" htpasswd -niB "$user" | cut -d: -f2-
  else
    die "Need htpasswd or Docker to generate AdGuard password hash"
  fi
}
