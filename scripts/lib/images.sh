#!/usr/bin/env bash
# Container image references. compose/docker-compose.yml is the single source of
# truth (Dependabot keeps it updated); helper scripts resolve tool images here.
# shellcheck shell=bash

pg_compose_file() {
  local self_dir cand
  self_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
  for cand in "${PG_COMPOSE_FILE:-}" \
    "${REMOTE_DIR:+${REMOTE_DIR}/compose/docker-compose.yml}" \
    "${self_dir}/../../compose/docker-compose.yml"; do
    [[ -n "$cand" && -f "$cand" ]] && { printf '%s\n' "$cand"; return 0; }
  done
  return 1
}

# pg_compose_image <service> — prints the pinned image (tag@digest) of a compose service.
pg_compose_image() {
  local svc="$1" file
  file="$(pg_compose_file)" || return 1
  awk -v want="  ${svc}:" '
    $0 == want { inside = 1; next }
    inside && /^  [^ #]/ { exit }
    inside && $1 == "image:" { print $2; found = 1; exit }
    END { exit !found }' "$file"
}
