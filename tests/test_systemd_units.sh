#!/usr/bin/env bash
# Behavioural test for scripts/lib/systemd-units.sh (placeholder rendering).
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# shellcheck source=../scripts/lib/systemd-units.sh
source "$ROOT/scripts/lib/systemd-units.sh"
fail() { echo "[test-systemd-units] FAIL: $*" >&2; exit 1; }
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
cat >"$tmp/ok.service" <<'UNIT'
[Service]
User=PI_USER
Group=PI_USER
SocketGroup=PI_USER
Environment=PI_USER=PI_USER
Environment=REMOTE_DIR=/home/PI_USER/pi-gateway
ExecStartPre=/bin/sh -c 'chown PI_USER:PI_USER /run/x'
UNIT
out="$(pg_render_unit "$tmp/ok.service" alice /srv/gw)"
grep -qx 'User=alice' <<<"$out" || fail "User"
grep -qx 'SocketGroup=alice' <<<"$out" || fail "SocketGroup"
grep -qx 'Environment=PI_USER=alice' <<<"$out" || fail "Environment=PI_USER"
grep -qx 'Environment=REMOTE_DIR=/srv/gw' <<<"$out" || fail "REMOTE_DIR"
grep -q 'chown alice:alice' <<<"$out" || fail "chown"
printf '[Service]\nExecStart=/opt/PI_USER/x\n' >"$tmp/bad.service"
if pg_render_unit "$tmp/bad.service" alice /srv/gw >/dev/null 2>&1; then
  fail "unresolved placeholder accepted"
fi
for unit in "$ROOT"/host/systemd/*.service "$ROOT"/host/systemd/*.timer "$ROOT"/host/systemd/*.socket "$ROOT"/host/systemd/*.path; do
  [[ "${unit##*/}" == pi-gateway-ipv6-ula.service ]] && continue  # own __ULA_CIDR__ placeholders
  pg_render_unit "$unit" alice /srv/gw >/dev/null || fail "render ${unit##*/}"
done
echo "[test-systemd-units] OK"
