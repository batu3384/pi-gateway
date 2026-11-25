#!/usr/bin/env bash
# CI: render the HTTPS configuration with a throwaway certificate and let Caddy
# validate it, so the TLS path (the production default) is tested, not only HTTP.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"
[[ ! -e .env ]] || { echo "[ci-tls] ERROR: .env exists — run on a clean checkout" >&2; exit 1; }
domain="$(sed -n 's/^LAN_DOMAIN=//p' .github/ci.env.fixture)"
domain="${domain:-home}"
certs="config/caddy/certs"
created_certs=0
[[ -d "$certs" ]] || created_certs=1
cleanup() {
  rm -f .env
  [[ "$created_certs" -eq 1 ]] && rm -rf "$certs"
  return 0
}
trap cleanup EXIT
sed -e 's/^ENABLE_TLS=.*/ENABLE_TLS=true/' -e '/^WEAK_TLS_OK=/d' .github/ci.env.fixture >.env
mkdir -p "$certs"
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj "/CN=*.${domain}" \
  -addext "subjectAltName=DNS:*.${domain},DNS:${domain}" \
  -keyout "$certs/${domain}-key.pem" -out "$certs/${domain}.pem" >/dev/null 2>&1
CI=true ./scripts/mac/render-config.sh
image="$(grep -oE 'image: caddy:[^ ]+' compose/docker-compose.yml | head -1 | cut -d' ' -f2)"
docker run --rm --network none \
  -v "$ROOT/config/caddy/Caddyfile:/etc/caddy/Caddyfile:ro" \
  -v "$ROOT/$certs:/etc/caddy/certs:ro" \
  "$image" caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile
echo "[ci-tls] OK: HTTPS Caddyfile renders and validates"
