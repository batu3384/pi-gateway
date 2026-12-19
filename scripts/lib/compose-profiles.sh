#!/usr/bin/env bash
# shellcheck shell=bash
# docker compose --profile bayraklari (.env'den)

compose_profiles() {
  local -a profiles=()
  [[ "${ENABLE_CADDY:-true}" == "true" ]] && profiles+=(--profile caddy)
  [[ "${ENABLE_GATUS:-true}" == "true" ]] && profiles+=(--profile gatus)
  [[ "${ENABLE_DOZZLE:-false}" == "true" ]] && profiles+=(--profile dozzle)
  [[ "${ENABLE_NETALERTX:-true}" == "true" ]] && profiles+=(--profile netalert)
  [[ "${ENABLE_CROWDSEC:-true}" == "true" ]] && profiles+=(--profile crowdsec)
  [[ -n "${CLOUDFLARE_TUNNEL_TOKEN:-}" ]] && profiles+=(--profile cloudflare)
  [[ "${ENABLE_MONITORING:-true}" == "true" ]] && profiles+=(--profile monitoring)
  [[ "${ENABLE_GRAFANA:-false}" == "true" ]] && profiles+=(--profile grafana)
  [[ "${ENABLE_VAULTWARDEN:-false}" == "true" ]] && profiles+=(--profile vaultwarden)
  printf '%s\n' "${profiles[@]}"
}

load_compose_profiles() {
  profiles=()
  local profile
  while IFS= read -r profile; do
    [[ -n "$profile" ]] && profiles[${#profiles[@]}]="$profile"
  done < <(compose_profiles)
}
