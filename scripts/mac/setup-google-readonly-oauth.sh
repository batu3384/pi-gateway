#!/usr/bin/env bash
# Mac: Read-only Google OAuth (gmail.readonly + calendar.readonly) setup for Pi Personal Ops.
# Runs an interactive loopback OAuth flow on Mac, verifies strictly read-only scopes,
# and installs /etc/pi-gateway/google-readonly-oauth.json (root:root, 0600) on the Pi.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../lib/common.sh
source "$SCRIPT_DIR/../lib/common.sh"

CRED_FILE="${1:-}"
if [[ -z "$CRED_FILE" || ! -f "$CRED_FILE" ]]; then
  cat >&2 <<'EOF'
Usage: setup-google-readonly-oauth.sh <google-desktop-client-secret.json>

1. Google Cloud Console -> APIs & Services -> Enable Gmail API & Google Calendar API.
2. OAuth consent screen -> Add your Gmail address as Test User.
3. Credentials -> Create OAuth client ID (Application type: Desktop app) -> Download JSON.
4. Run this script with that JSON path; it only requests gmail.readonly + calendar.readonly
   and installs the refresh token on the Pi at /etc/pi-gateway/google-readonly-oauth.json (0600, root:root).
EOF
  exit 2
fi

load_env
PI_USER="${PI_USER:-pi}"
PI_HOST="$(deploy_host)"
[[ -n "$PI_HOST" ]] || { echo "PI_DEPLOY_HOST/PI_STATIC_IP .env icinde bos" >&2; exit 1; }

TMP_OUT="$(mktemp)"
chmod 600 "$TMP_OUT"
trap 'rm -f "$TMP_OUT"' EXIT

python3 - "$CRED_FILE" "$TMP_OUT" <<'PY'
import base64
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
import secrets
import sys
import urllib.parse
import urllib.request
import webbrowser

ALLOWED_SCOPES = {
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/calendar.readonly",
}

raw = json.loads(open(sys.argv[1], encoding="utf-8").read())
cfg = raw.get("installed") or raw.get("web") or {}
client_id = cfg.get("client_id", "")
client_secret = cfg.get("client_secret", "")
if not client_id or not client_secret:
    raise SystemExit("Gecersiz Google OAuth JSON (installed.client_id/client_secret eksik)")

verifier = secrets.token_urlsafe(48)
challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
state = secrets.token_urlsafe(24)
result = {}


class Callback(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def do_GET(self):
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        result["code"] = (qs.get("code") or [""])[0]
        result["state"] = (qs.get("state") or [""])[0]
        result["error"] = (qs.get("error") or [""])[0]
        body = b"OAuth alindi. Bu pencereyi kapatip terminale donebilirsiniz."
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


server = HTTPServer(("127.0.0.1", 0), Callback)
port = server.server_address[1]
redirect_uri = f"http://127.0.0.1:{port}/callback"
auth_url = "https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode(
    {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": " ".join(sorted(ALLOWED_SCOPES)),
        "access_type": "offline",
        "prompt": "consent",
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
)
print("Tarayicida salt okunur Google OAuth onayi aciliyor...")
webbrowser.open(auth_url)
server.handle_request()
server.server_close()

if result.get("error") or not result.get("code") or result.get("state") != state:
    raise SystemExit(f"OAuth tamamlanamadi: {result.get('error') or 'state/code hatasi'}")

data = urllib.parse.urlencode(
    {
        "client_id": client_id,
        "client_secret": client_secret,
        "code": result["code"],
        "code_verifier": verifier,
        "grant_type": "authorization_code",
        "redirect_uri": redirect_uri,
    }
).encode()
req = urllib.request.Request("https://oauth2.googleapis.com/token", data=data, method="POST")
with urllib.request.urlopen(req, timeout=20) as resp:
    tok = json.loads(resp.read().decode())

refresh = tok.get("refresh_token", "")
granted = set((tok.get("scope") or "").split())
if not refresh:
    raise SystemExit("refresh_token alinamadi (Google hesap izinlerinden uygulamayi kaldirip tekrar deneyin)")
if not granted or not granted.issubset(ALLOWED_SCOPES):
    raise SystemExit(f"Beklenmeyen scope verildi: {sorted(granted)}")

payload = {
    "client_id": client_id,
    "client_secret": client_secret,
    "refresh_token": refresh,
    "token_uri": "https://oauth2.googleapis.com/token",
    "scopes": sorted(granted),
}
fd = os.open(sys.argv[2], os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(fd, "w", encoding="utf-8") as fh:
    json.dump(payload, fh, indent=2)
print(f"Scope dogrulandi: {', '.join(sorted(granted))}")
PY

ssh -o BatchMode=yes "$PI_USER@$PI_HOST" \
  'sudo install -d -m 755 -o root -g root /etc/pi-gateway && sudo tee /etc/pi-gateway/google-readonly-oauth.json >/dev/null && sudo chown root:root /etc/pi-gateway/google-readonly-oauth.json && sudo chmod 600 /etc/pi-gateway/google-readonly-oauth.json && sudo systemctl start pi-personal-ops-sync.service' <"$TMP_OUT"

echo "[google-oauth] /etc/pi-gateway/google-readonly-oauth.json kuruldu ve ilk sync tetiklendi."
