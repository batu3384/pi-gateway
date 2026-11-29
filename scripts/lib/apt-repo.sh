#!/usr/bin/env bash
# Third-party apt repositories with pinned signing-key fingerprints
# (replaces "curl | sh" installers: the key is verified before apt trusts it).
# shellcheck shell=bash

# pg_apt_repo <name> <key_url> <fingerprint> <keyring_path> <deb_line>
# keyring_path ending in .asc keeps the armored key; anything else is dearmored.
pg_apt_repo() {
  local name="$1" key_url="$2" fpr="$3" keyring="$4" deb_line="$5" tmp got
  command -v gpg >/dev/null 2>&1 || sudo apt-get install -y -qq gnupg
  tmp="$(mktemp)"
  curl -fsSL --retry 3 --max-time 60 -o "$tmp" "$key_url" || { rm -f "$tmp"; return 1; }
  got="$(gpg --show-keys --with-colons "$tmp" 2>/dev/null | awk -F: '$1 == "fpr" {print $10; exit}')"
  if [[ "$got" != "$fpr" ]]; then
    echo "[apt-repo] ERROR: ${name} signing key fingerprint mismatch (got ${got:-none})" >&2
    rm -f "$tmp"
    return 1
  fi
  sudo install -d -m 0755 "$(dirname "$keyring")"
  if [[ "$keyring" == *.asc ]]; then
    sudo install -m 0644 "$tmp" "$keyring"
  else
    gpg --dearmor <"$tmp" 2>/dev/null | sudo tee "$keyring" >/dev/null || cat "$tmp" | sudo tee "$keyring" >/dev/null
    sudo chmod 0644 "$keyring"
  fi
  rm -f "$tmp"
  printf '%s\n' "$deb_line" | sudo tee "/etc/apt/sources.list.d/${name}.list" >/dev/null
  sudo apt-get update -qq
}

pg_os_codename() {
  # shellcheck disable=SC1091
  (. /etc/os-release && printf '%s\n' "${VERSION_CODENAME:?}")
}
