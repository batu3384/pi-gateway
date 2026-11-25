#!/usr/bin/env bash
# Secret scan with a pinned, checksum-verified gitleaks binary.
# 1) Canary: a generated fake token must be detected with the repo config
#    (guards against a config that silently loads zero rules).
# 2) Full git history scan must be clean.
set -euo pipefail

GITLEAKS_VERSION="8.30.1"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
CONFIG="$ROOT/.gitleaks.toml"

log() { printf '[secret-scan] %s\n' "$*"; }
die() { log "ERROR: $*" >&2; exit 1; }

case "$(uname -s)-$(uname -m)" in
  Linux-x86_64) asset="linux_x64"; sha="551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb" ;;
  Linux-aarch64) asset="linux_arm64"; sha="e4a487ee7ccd7d3a7f7ec08657610aa3606637dab924210b3aee62570fb4b080" ;;
  Darwin-arm64) asset="darwin_arm64"; sha="b40ab0ae55c505963e365f271a8d3846efbc170aa17f2607f13df610a9aeb6a5" ;;
  *) die "unsupported platform: $(uname -s)-$(uname -m)" ;;
esac

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
tarball="gitleaks_${GITLEAKS_VERSION}_${asset}.tar.gz"
curl -fsSL --retry 3 --max-time 120 -o "$work/$tarball" \
  "https://github.com/gitleaks/gitleaks/releases/download/v${GITLEAKS_VERSION}/${tarball}"
if command -v sha256sum >/dev/null 2>&1; then
  actual="$(sha256sum "$work/$tarball" | awk '{print $1}')"
else
  actual="$(shasum -a 256 "$work/$tarball" | awk '{print $1}')"
fi
[[ "$actual" == "$sha" ]] || die "checksum mismatch for $tarball"
tar -xzf "$work/$tarball" -C "$work" gitleaks
gl="$work/gitleaks"

mkdir -p "$work/canary"
token="ghp_$(python3 -c 'import secrets, string; print("".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(36)))')"
printf 'github_token = %s\n' "$token" >"$work/canary/leak.env"
if "$gl" dir --no-banner --redact --log-level error -c "$CONFIG" "$work/canary" >/dev/null 2>&1; then
  die "canary token was NOT detected — .gitleaks.toml loads no effective rules"
fi
log "canary detected (ruleset active)"

"$gl" git --no-banner --redact --log-level warn -c "$CONFIG" "$ROOT" \
  || die "secrets found in git history"
log "git history clean"
