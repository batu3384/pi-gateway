#!/usr/bin/env bash
# shellcheck shell=bash
# AdGuard Home API yardimcilari (pi scriptleri tarafindan source edilir)

agh_login() {
  local base="$1" cookie="$2" user="$3" password="$4"
  local max_attempts="${5:-10}"
  local cache="${ADGUARD_SESSION_CACHE:-/run/pi-gateway/agh-session.cookie}"
  local use_cache=0
  if [[ -n "$cache" && ( "$base" == http://127.0.0.1:* || "$base" == http://localhost:* ) ]]; then
    local cache_dir
    cache_dir="$(dirname "$cache")"
    if [[ ! -d "$cache_dir" || ! -w "$cache_dir" || ( -e "$cache" && ! -w "$cache" ) ]]; then
      if [[ -z "${ADGUARD_SESSION_CACHE:-}" ]]; then
        cache="/tmp/agh-session-$(id -u).cookie"
        cache_dir="/tmp"
      fi
    fi
    if [[ -d "$cache_dir" && -w "$cache_dir" ]] && { [[ ! -e "$cache" ]] || { [[ -O "$cache" || "$(id -u)" -eq 0 ]] && [[ -w "$cache" ]]; }; }; then
      use_cache=1
    fi
  fi

  if [[ "$use_cache" -eq 1 && -s "$cache" ]]; then
    local st_code=""
    st_code="$(curl -sS --connect-timeout 3 --max-time 8 -b "$cache" -w '%{http_code}' -o /dev/null "${base}/control/status" 2>/dev/null || true)"
    if [[ "$st_code" == "200" ]]; then
      cp -- "$cache" "$cookie" && chmod 600 "$cookie"
      return 0
    fi
  fi

  local attempt payload http_code rc
  payload="$(printf '%s\0%s' "$user" "$password" \
    | python3 -c 'import json,sys
raw=sys.stdin.buffer.read().split(b"\0",1)
if len(raw) != 2:
    raise SystemExit("credential payload missing")
print(json.dumps({"name": raw[0].decode("utf-8"), "password": raw[1].decode("utf-8")}, ensure_ascii=False))')" || return 1

  for ((attempt = 1; attempt <= max_attempts; attempt++)); do
    rc=0
    http_code="$(printf '%s\n' "$payload" \
      | curl -sS --connect-timeout 3 --max-time 15 -c "$cookie" -w '%{http_code}' -o /dev/null \
        -X POST "${base}/control/login" \
        -H 'Content-Type: application/json' \
        --data-binary @- 2>/dev/null)" || rc=$?
    if [[ "$rc" -eq 0 && ( "$http_code" == "200" || -z "$http_code" ) ]]; then
      chmod 600 "$cookie" 2>/dev/null || true
      if [[ "$use_cache" -eq 1 && -s "$cookie" ]]; then
        local tmp_cache
        tmp_cache="$(mktemp "${cache}.XXXXXX" 2>/dev/null || true)"
        if [[ -n "$tmp_cache" ]]; then
          cp -- "$cookie" "$tmp_cache" && chmod 600 "$tmp_cache" && mv -f -- "$tmp_cache" "$cache" || rm -f -- "$tmp_cache"
        fi
      fi
      return 0
    fi
    # Do not hammer /control/login on rate-limit (429) or auth rejection (401/403).
    if [[ "$http_code" == "429" || "$http_code" == "401" || "$http_code" == "403" ]]; then
      return 1
    fi
    (( attempt < max_attempts )) && sleep 2
  done
  return 1
}

agh_dns_info() {
  local base="$1" cookie="$2"
  curl -fsS --max-time 15 -b "$cookie" "${base}/control/dns_info"
}

agh_enabled_rules() {
  local base="$1" cookie="$2"
  curl -fsS --max-time 15 -b "$cookie" "${base}/control/filtering/status" | python3 -c '
import json, sys
d = json.load(sys.stdin)
if not isinstance(d.get("filters"), list):
    sys.exit(1)
if d.get("enabled") is not True:
    sys.exit(2)
print(sum(int(f.get("rules_count") or 0) for f in d["filters"] if f.get("enabled") is True))
' 2>/dev/null
}
