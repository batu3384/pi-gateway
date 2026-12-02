#!/usr/bin/env bash
# Read-only DNS probes. dig can exit successfully even when the DNS query fails.

_dns_a_reply_ok() {
  local mode="$1" server="$2" port="$3" seconds="$4" name="$5" reply
  shift 5
  reply="$(LC_ALL=C dig -r +noall +comments +answer "+time=$seconds" +tries=1 \
    "@$server" -p "$port" "$name" A "$@" 2>/dev/null)" || return 1
  awk -v mode="$mode" '
    /^;; ->>HEADER<<-/ {
      headers++
      if (match($0, /status: [A-Z0-9]+,/)) status = substr($0, RSTART + 8, RLENGTH - 9)
    }
    /^;; flags:/ {
      flagLines++
      split($0, fields, "; ")
      flags = " " fields[2] " "
      ad = flags ~ /[[:space:]]ad[[:space:]]/
      qr = flags ~ /[[:space:]]qr[[:space:]]/
      tc = flags ~ /[[:space:]]tc[[:space:]]/
      if (match($0, /ANSWER: [0-9]+,/)) answers = substr($0, RSTART + 8, RLENGTH - 9)
    }
    $3 == "IN" && $4 == "A" && NF == 5 && $0 !~ /^;/ {
      aRecords++
      if (split($5, octet, /[.]/) != 4) next
      for (i = 1; i <= 4; i++) if (octet[i] !~ /^[0-9]+$/ || octet[i] + 0 > 255) next
      if (octet[1] + 0 != 0 && octet[1] + 0 != 127) answer = 1
    }
    END {
      valid = headers == 1 && flagLines == 1 && qr && !tc
      if (mode == "sigfail") exit !(valid && status == "SERVFAIL" && answers == "0" && !aRecords)
      exit !(valid && status == "NOERROR" && answers + 0 > 0 && answer && (mode != "dnssec" || ad))
    }
  ' <<<"$reply"
}

dns_positive_a_ok() {
  _dns_a_reply_ok positive "$1" "${2:-53}" "${3:-2}" cloudflare.com
}

unbound_dnssec_ad_ok() {
  local port="${1:-${UNBOUND_PORT:-5335}}"
  _dns_a_reply_ok dnssec 127.0.0.1 "$port" 2 cloudflare.com +dnssec
}

# Comcast bogus-signature domain. +time=3 ilk cache miss'te timeout olabilir.
unbound_dnssec_sigfail_ok() {
  local port="${1:-${UNBOUND_PORT:-5335}}"
  _dns_a_reply_ok sigfail 127.0.0.1 "$port" 8 dnssec-failed.org
}
