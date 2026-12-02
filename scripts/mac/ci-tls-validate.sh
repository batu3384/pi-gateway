#!/usr/bin/env bash
# CI: render the HTTPS configuration with a throwaway certificate and let Caddy
# validate it, so the TLS path (the production default) is tested, not only HTTP.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
stage="$(mktemp -d)"
container=""
cleanup() {
  if [[ -n "$container" ]]; then
    docker rm -fv "$container" >/dev/null || echo "[ci-tls] WARN: could not remove test container" >&2
  fi
  rm -rf "$stage"
}
trap cleanup EXIT
# Keep rendered files and credentials out of the checkout, including ignored files.
mkdir "$stage/source"
git -C "$ROOT" ls-files -z -- .github/ci.env.fixture config compose host scripts tests \
  | rsync -a --from0 --files-from=- "$ROOT/" "$stage/source/"
cd "$stage/source"
domain="$(sed -n 's/^LAN_DOMAIN=//p' .github/ci.env.fixture)"
domain="${domain:-home}"
certs="config/caddy/certs"
sed -e 's/^ENABLE_TLS=.*/ENABLE_TLS=true/' -e '/^WEAK_TLS_OK=/d' .github/ci.env.fixture >.env
mkdir -p "$certs"
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj "/CN=*.${domain}" \
  -addext "subjectAltName=DNS:gateway.${domain},DNS:panel.${domain},DNS:status.${domain},DNS:dns.${domain},DNS:logs.${domain},DNS:grafana.${domain},DNS:devices.${domain}" \
  -keyout "$certs/${domain}-key.pem" -out "$certs/${domain}.pem" >/dev/null 2>&1
CI=true ./scripts/mac/render-config.sh
image="$(grep -oE 'image: caddy:[^ ]+' compose/docker-compose.yml | head -1 | cut -d' ' -f2)"
docker run --rm --network none \
  -v "$PWD/config/caddy/Caddyfile:/etc/caddy/Caddyfile:ro" \
  -v "$PWD/$certs:/etc/caddy/certs:ro" \
  "$image" caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile
cat >"$stage/previous" <<'EOF'
# BEGIN DIRECT IP PANELS
http://192.0.2.20 {
    import security_headers
    respond "direct fixture"
}
# END DIRECT IP PANELS
# BEGIN TAILSCALE PANEL fixture.example.test
http://fixture.example.test:8088 {
    respond "tailscale fixture"
}
# END TAILSCALE PANEL fixture.example.test
EOF
mkdir -m 700 "$stage/tree"
for release in initial candidate unhealthy; do
  status=200
  if [[ "$release" == unhealthy ]]; then status=503; fi
  {
    cat config/caddy/Caddyfile
    printf '\nhttp://127.0.0.1:8090 {\n    respond "%s" %s\n}\n' "$release" "$status"
  } >"$stage/candidate"
  python3 -B scripts/lib/caddy-tls-transaction.py "$stage/tree" "$release" "$domain" \
    "$stage/candidate" "$stage/previous" "$certs/${domain}.pem" "$certs/${domain}-key.pem"
done
ln -s releases/initial "$stage/tree/active"
docker run --rm --network none -v "$stage/tree:/etc/caddy/tls-releases:ro" \
  "$image" caddy validate --config /etc/caddy/tls-releases/active/Caddyfile --adapter caddyfile
container="$(docker run -d --network none -v "$stage/tree:/etc/caddy/tls-releases:ro" \
  "$image" caddy run --config /etc/caddy/tls-releases/active/Caddyfile --adapter caddyfile)"
python3 -B - "$stage/tree" "$container" <<'PY'
from pathlib import Path
import runpy
import subprocess
import sys
import time

root, container = Path(sys.argv[1]), sys.argv[2]
tls = runpy.run_path("scripts/lib/caddy-tls-transaction.py")

def docker_exec(*args, check=True):
    return subprocess.run(["docker", "exec", container, *args], capture_output=True,
                          text=True, timeout=8, check=check)

def caddy(action, config):
    inside = "/etc/caddy/tls-releases/" + config.relative_to(root).as_posix()
    docker_exec("caddy", action, "--config", inside, "--adapter", "caddyfile")

def request(host, port):
    return docker_exec("wget", "-S", "-O", "-", "-T", "2", "--header", f"Host: {host}",
                       f"http://127.0.0.1:{port}/", check=False)

def verify(release):
    response = request("127.0.0.1:8090", 8090)
    if release.name == "unhealthy" and "HTTP/1.1 503 " in response.stderr:
        raise ValueError("candidate served HTTP 503")
    if response.returncode or response.stdout != release.name:
        raise RuntimeError(f"Expected live release {release.name!r}: {response.stderr}")
    for host, port, marker in (("192.0.2.20", 80, "direct fixture"),
                               ("fixture.example.test:8088", 8088, "tailscale fixture")):
        response = request(host, port)
        if response.returncode or response.stdout != marker:
            raise RuntimeError(f"Local panel {host!r} not served: {response.stderr}")

for attempt in range(30):
    if request("127.0.0.1:8090", 8090).returncode == 0:
        break
    time.sleep(0.2)
else:
    raise RuntimeError("Directory-mounted Caddy did not start")

transaction = tls["CaddyTLS"](root, lambda release: caddy("validate", release / "Caddyfile"),
                             lambda config: caddy("reload", config), verify)
assert transaction.activate("candidate")
try:
    transaction.activate("unhealthy")
except tls["TransactionError"] as error:
    assert isinstance(error.__cause__, ValueError) and str(error.__cause__) == "candidate served HTTP 503", error
    assert "previous release restored and verified" in str(error), error
else:
    raise AssertionError("Unhealthy release did not roll back")
assert (root / "active").readlink() == Path("releases/candidate")
assert not transaction.journal.exists()
verify(root / "releases/candidate")
PY
docker cp "$container:/usr/bin/caddy" "$stage/caddy"
CADDY_TEST_BIN="$stage/caddy" python3 -B -m unittest discover -s tests -p 'test_caddy_*.py'
echo "[ci-tls] OK: legacy HTTPS validation and directory-mounted reload/rollback"
