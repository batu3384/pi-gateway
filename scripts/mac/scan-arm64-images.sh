#!/usr/bin/env bash
# Scan the exact deployed ARM64 image manifests, not similarly named local tags.
set -euo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
[[ $# -eq 1 && -d "$1" ]] || {
  echo "Usage: bash $0 EXISTING_REPORT_DIRECTORY" >&2
  exit 2
}
reports="$(cd "$1" && pwd)"
command -v trivy >/dev/null || { echo "Install Trivy before scanning" >&2; exit 2; }
images="$(awk '/^[[:space:]]+image:[[:space:]]/ {print $2}' "$root/compose/docker-compose.yml" | sort -u)"
[[ -n "$images" ]] || exit 1
umask 077
while IFS= read -r image; do
  [[ "$image" =~ ^[A-Za-z0-9./_:-]+@sha256:[a-f0-9]{64}$ ]] || {
    echo "Expected digest-pinned image reference" >&2
    exit 1
  }
  digest="${image##*:}"
  dest="$reports/$digest"
  mkdir -p "$dest"
  trivy image --platform linux/arm64 --image-src remote --format cyclonedx \
    --output "$dest/sbom.cdx.json" "$image"
  trivy image --platform linux/arm64 --image-src remote --scanners vuln --severity HIGH,CRITICAL \
    --format json --output "$dest/advisories.json" "$image"
done <<<"$images"
