#!/usr/bin/env bash
# Run from a LAN client other than the Pi. No credentials or telemetry uploads.
set -eu
if [[ $# -ne 3 ]]; then
  echo "Usage: bash $0 DNS_SERVER LOCAL_RECORD EXPECTED_LOCAL_IPV4" >&2
  exit 2
fi
server=$1
record=$2
expected=$3
rc=0
probe() {
  local check=$1 name=$2 expected_answer=$3 answers result=0
  if answers="$(dig "@$server" +time=2 +tries=1 +short "$name" A 2>/dev/null)"; then
    if [[ -n "$expected_answer" ]]; then
      grep -Fxq "$expected_answer" <<<"$answers" && result=1
    elif grep -Eq '^[0-9]+(\.[0-9]+){3}$' <<<"$answers" && ! grep -Fxq '0.0.0.0' <<<"$answers"; then
      result=1
    fi
  fi
  printf '%s %s %s\n' "$(date -u +%FT%TZ)" "$check" "$result"
  if [[ "$result" == 0 ]]; then rc=1; fi
}
probe local "$record" "$expected"
probe internet example.org ""
probe blocking doubleclick.net 0.0.0.0
exit "$rc"
