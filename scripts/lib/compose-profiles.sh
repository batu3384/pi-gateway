#!/usr/bin/env bash
# shellcheck shell=bash
# docker compose --profile bayraklari (.env'den)

compose_profiles() {
  local -a profiles=()
  [[ "${ENABLE_CADDY:-true}" == "true" ]] && profiles+=(--profile caddy)
  [[ "${ENABLE_GATUS:-true}" == "true" ]] && profiles+=(--profile gatus)
  [[ "${ENABLE_DOZZLE:-false}" == "true" ]] && profiles+=(--profile dozzle)
  [[ "${ENABLE_NETALERTX:-false}" == "true" ]] && profiles+=(--profile netalert)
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

reconcile_disabled_panels() {
  local project_dir containers id service name
  project_dir="$(cd "${REMOTE_DIR:?}/compose" && pwd -P)" || return 1
  containers="$(docker ps -a --filter "label=com.docker.compose.project.working_dir=$project_dir" \
    --format '{{.ID}} {{.Label "com.docker.compose.service"}} {{.Names}}')" || return 1
  while read -r id service name; do
    [[ -n "$id" && "$name" == "$service" ]] || continue
    case "$service" in
      grafana) [[ "${ENABLE_GRAFANA:-false}" == false ]] || continue ;;
      dozzle|docker-socket-proxy) [[ "${ENABLE_DOZZLE:-false}" == false ]] || continue ;;
      netalertx) [[ "${ENABLE_NETALERTX:-false}" == false ]] || continue ;;
      *) continue ;;
    esac
    # Never target a replacement by name, remove volumes, or discard the inventory container.
    docker stop "$id" >/dev/null || return 1
    if [[ "$service" != netalertx ]]; then
      docker rm "$id" >/dev/null || return 1
    fi
    printf '[panels] %s disabled; persistent data retained\n' "$service"
  done <<<"$containers"
}
