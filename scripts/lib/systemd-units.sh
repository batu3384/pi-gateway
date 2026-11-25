#!/usr/bin/env bash
# Render and install systemd units from host/systemd templates. One implementation
# for bootstrap, install-privileged-scripts and the setup-* helpers, so every
# installer resolves the PI_USER placeholders the same way.
# shellcheck shell=bash

# pg_unit_owner <remote_dir> — the non-root account that replaces PI_USER.
pg_unit_owner() {
  local remote_dir="$1" owner="${PI_USER:-${SUDO_USER:-${USER:-pi}}}"
  if [[ "$owner" == "root" && "$remote_dir" =~ /home/([^/]+)/ ]]; then
    owner="${BASH_REMATCH[1]}"
  fi
  printf '%s\n' "$owner"
}

# pg_render_unit <src> <owner> <remote_dir> — prints the unit; fails on a leftover placeholder.
pg_render_unit() {
  local src="$1" owner="$2" remote_dir="$3" out
  out="$(sed -e "s|/home/PI_USER/pi-gateway|${remote_dir}|g" \
    -e "s|/home/PI_USER|/home/${owner}|g" \
    -e "s|Environment=PI_USER=PI_USER|Environment=PI_USER=${owner}|g" \
    -e "s|User=PI_USER|User=${owner}|g" \
    -e "s|Group=PI_USER|Group=${owner}|g" \
    -e "s|chown PI_USER:PI_USER|chown ${owner}:${owner}|g" \
    -e "s|NOTIFY_OWNER=PI_USER|NOTIFY_OWNER=${owner}|g" \
    "$src")" || return 1
  if grep -v '^Environment=PI_USER=' <<<"$out" | grep -q 'PI_USER'; then
    echo "[systemd-units] ERROR: unresolved PI_USER placeholder in ${src##*/}" >&2
    return 1
  fi
  printf '%s\n' "$out"
}

# pg_install_unit <unit> <remote_dir> [owner] — host/systemd/<unit> -> /etc/systemd/system/<unit>.
pg_install_unit() {
  local unit="$1" remote_dir="$2" owner="${3:-}" src tmp
  src="${remote_dir}/host/systemd/${unit}"
  [[ -f "$src" ]] || { echo "[systemd-units] ERROR: missing unit ${src}" >&2; return 1; }
  [[ -n "$owner" ]] || owner="$(pg_unit_owner "$remote_dir")"
  tmp="$(mktemp)"
  if ! pg_render_unit "$src" "$owner" "$remote_dir" >"$tmp"; then
    rm -f "$tmp"
    return 1
  fi
  if [[ "${EUID}" -eq 0 ]]; then
    install -o root -g root -m 644 "$tmp" "/etc/systemd/system/${unit}"
  else
    sudo install -o root -g root -m 644 "$tmp" "/etc/systemd/system/${unit}"
  fi
  rm -f "$tmp"
}
