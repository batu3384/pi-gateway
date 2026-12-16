#!/usr/bin/env bash
# AdGuard DNS ayarlari: UDP upstream, TTL, PTR, timeout, ratelimit, cache, querylog/stats retention
set -euo pipefail
REMOTE_DIR="${REMOTE_DIR:-/home/${USER}/pi-gateway}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
_PG_ENV_LIB="${SCRIPT_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)}/../lib/env-file.sh"
PG_SCRIPT_NAME="$(basename "$0")"
# shellcheck source=../lib/env-file.sh
source "${_PG_ENV_LIB:?}"
read_remote_dotenv || { echo "[${PG_SCRIPT_NAME:-script}] HATA: .env dotenv parser hatasi" >&2; exit 1; }
source "$SCRIPT_DIR/../lib/adguard-api.sh"
AGH_ADMIN_USER="${AGH_ADMIN_USER:-admin}"
AGH_ADMIN_PASSWORD="${AGH_ADMIN_PASSWORD:-}"
ADGUARD_WEB_PORT="${ADGUARD_WEB_PORT:-8080}"
UNBOUND_PORT="${UNBOUND_PORT:-5335}"
BASE="http://127.0.0.1:${ADGUARD_WEB_PORT}"
[[ -n "$AGH_ADMIN_PASSWORD" ]] || { echo "[adguard-dns] AGH_ADMIN_PASSWORD bos"; exit 1; }
COOKIE="$(mktemp)"
DNS_INFO="$(mktemp)"
trap 'rm -f "$COOKIE" "$DNS_INFO"' EXIT
log() { echo "[adguard-dns] $*"; }
agh_login "$BASE" "$COOKIE" "$AGH_ADMIN_USER" "$AGH_ADMIN_PASSWORD" || {
  log "AdGuard login basarisiz"
  exit 1
}
curl -fsS --max-time 15 -b "$COOKIE" "${BASE}/control/dns_info" > "$DNS_INFO"
BLOCKED_TTL="${ADGUARD_BLOCKED_TTL:-60}"
UPSTREAM_TIMEOUT="${ADGUARD_UPSTREAM_TIMEOUT:-2}"
# 0 = kapali. :53 UFW ile LAN+Tailscale'e kisitli; amplifikasyon riski yok. Sayfa acilisi
# (30 domain x A/AAAA/HTTPS) 50/s'i asar → sessiz drop → istemci modem DNS2'ye (filtresiz) kacar.
RATELIMIT="${ADGUARD_RATELIMIT:-0}"
# AGH default subnet /24 = tum LAN tek kova (donma). /32 = cihaz basi.
RATE_V4="${ADGUARD_RATELIMIT_SUBNET_IPV4:-32}"
RATE_V6="${ADGUARD_RATELIMIT_SUBNET_IPV6:-128}"
CACHE_SIZE="${ADGUARD_CACHE_SIZE:-16777216}"
# 0 = upstream TTL (Unbound zaten cache-min-ttl=60 + RFC 8767 serve-expired yonetir; cift clamping yok).
CACHE_TTL_MIN="${ADGUARD_CACHE_TTL_MIN:-0}"
CACHE_OPTIMISTIC="${ADGUARD_CACHE_OPTIMISTIC:-false}"
# IPv6 Happy Eyeballs: yavaş AAAA (WAN) video açılışını bekletir. true = yalnız A.
AAAA_DISABLED="${ADGUARD_AAAA_DISABLED:-true}"
# AGH API: gun (integer). YAML template 168h ile uyumlu.
QUERYLOG_DAYS="${ADGUARD_QUERYLOG_INTERVAL_DAYS:-7}"
STATS_DAYS="${ADGUARD_STATS_INTERVAL_DAYS:-7}"
export BLOCKED_TTL UPSTREAM_TIMEOUT RATELIMIT RATE_V4 RATE_V6 CACHE_SIZE CACHE_TTL_MIN CACHE_OPTIMISTIC AAAA_DISABLED QUERYLOG_DAYS STATS_DAYS BASE COOKIE UNBOUND_PORT DNS_INFO
python3 - <<'PY'
import json, os, subprocess, sys

base = os.environ["BASE"]
cookie = os.environ["COOKIE"]
unbound_port = int(os.environ["UNBOUND_PORT"])
blocked_ttl = int(os.environ["BLOCKED_TTL"])
upstream_timeout = int(os.environ["UPSTREAM_TIMEOUT"])
ratelimit = int(os.environ["RATELIMIT"])
rate_v4 = int(os.environ["RATE_V4"])
rate_v6 = int(os.environ["RATE_V6"])
cache_size = int(os.environ["CACHE_SIZE"])
cache_ttl_min = int(os.environ["CACHE_TTL_MIN"])
cache_optimistic = os.environ.get("CACHE_OPTIMISTIC", "false").strip().lower() in (
    "1",
    "true",
    "yes",
)
aaaa_disabled = os.environ.get("AAAA_DISABLED", "true").strip().lower() in (
    "1",
    "true",
    "yes",
)
querylog_days = int(os.environ["QUERYLOG_DAYS"])
stats_days = int(os.environ["STATS_DAYS"])

if ratelimit < 0 or cache_size < 1048576 or cache_ttl_min < 0:
    print("[adguard-dns] HATA: ratelimit/cache_size gecersiz", file=sys.stderr)
    sys.exit(1)
if rate_v4 < 1 or rate_v4 > 32 or rate_v6 < 1 or rate_v6 > 128:
    print("[adguard-dns] HATA: ratelimit subnet prefix gecersiz", file=sys.stderr)
    sys.exit(1)
if querylog_days < 1 or querylog_days > 90 or stats_days < 1 or stats_days > 90:
    print("[adguard-dns] HATA: querylog/stats interval 1..90 gun", file=sys.stderr)
    sys.exit(1)

with open(os.environ["DNS_INFO"]) as f:
    current = json.load(f)
desired = dict(current)
desired["upstream_dns"] = [
    f"udp://127.0.0.1:{unbound_port}",
]
# Bootstrap: AdGuard upstream hostnamelerini cozmek icin duz IP resolver ister (DoT URL gereksiz).
desired["bootstrap_dns"] = [f"127.0.0.1:{unbound_port}", "1.1.1.2", "1.0.0.2", "9.9.9.9"]
# Unbound olurse AGH SERVFAIL → cihazlar modem DNS2 (.1, filtresiz) → reklam.
# DoT :853 + IP-literal DoH/DoH3 :443 (bootstrap :53 gerektirmez; :853 kesilse de calisir).
desired["fallback_dns"] = [
    "tls://1.1.1.2",
    "tls://1.0.0.2",
    "https://1.1.1.2/dns-query",
    "https://1.0.0.2/dns-query",
    "h3://1.1.1.2/dns-query",
    "tls://9.9.9.9",
    "https://9.9.9.9/dns-query",
    "tls://dns.adguard-dns.com",
]
if "use_http3_upstreams" in desired:
    desired["use_http3_upstreams"] = True
desired["blocking_mode"] = "default"
desired["blocked_response_ttl"] = blocked_ttl
desired["upstream_timeout"] = upstream_timeout
desired["use_private_ptr_resolvers"] = False
desired["local_ptr_upstreams"] = []
desired["default_local_ptr_upstreams"] = []
desired["ratelimit"] = ratelimit
desired["ratelimit_subnet_len_ipv4"] = rate_v4
desired["ratelimit_subnet_len_ipv6"] = rate_v6
desired["cache_size"] = cache_size
desired["cache_optimistic"] = cache_optimistic
desired["cache_ttl_min"] = cache_ttl_min
desired["cache_ttl_max"] = 86400
# AGH JSON disable_ipv6; YAML tag aaaa_disabled. API aaaa_disabled yok — ignore + health false-green.
desired.pop("aaaa_disabled", None)
desired["disable_ipv6"] = aaaa_disabled


def dns_field_changed(key):
    if key == "default_local_ptr_upstreams":
        # API bos liste yerine router varsayilanini dondurur; PTR kapaliysa yoksay
        if desired.get("use_private_ptr_resolvers") is False:
            return False
    return current.get(key) != desired.get(key)


changed = [k for k in desired if dns_field_changed(k)]
if not changed:
    print("[adguard-dns] dns ayarlari zaten guncel")
else:
    body = json.dumps(desired)
    subprocess.run(
        [
            "curl", "-fsS", "--max-time", "15", "-b", cookie,
            "-X", "POST", f"{base}/control/dns_config",
            "-H", "Content-Type: application/json",
            "-d", body,
        ],
        check=True,
    )
    for k in changed:
        print(f"[adguard-dns] guncellendi: {k}={desired[k]!r}")
    if "disable_ipv6" in changed:
        subprocess.run(
            ["curl", "-fsS", "--max-time", "15", "-b", cookie, "-X", "POST", f"{base}/control/cache_clear"],
            check=False,
        )
        print("[adguard-dns] cache_clear (AAAA)")

if aaaa_disabled and os.environ.get("AAAA_FLUSH", "") == "1":
    subprocess.run(
        ["curl", "-fsS", "--max-time", "15", "-b", cookie, "-X", "POST", f"{base}/control/cache_clear"],
        check=False,
    )
    print("[adguard-dns] cache_clear (AAAA_FLUSH)")

# Querylog / stats retention (gun) — boot sirasinda AGH handler hazir olana kadar kisa retry
import time


def _agh_get_json(url, attempts=6, delay=2.0):
    last_err = None
    for idx in range(attempts):
        try:
            out = subprocess.check_output(
                ["curl", "-fsS", "--max-time", "15", "-b", cookie, url],
                text=True,
            )
            return json.loads(out)
        except (subprocess.CalledProcessError, json.JSONDecodeError) as exc:
            last_err = exc
            if idx + 1 < attempts:
                time.sleep(delay)
    raise last_err


ql = _agh_get_json(f"{base}/control/querylog_info")
st = _agh_get_json(f"{base}/control/stats_info")
ql_desired = {
    "enabled": True,
    "interval": querylog_days,
    "anonymize_client_ip": bool(ql.get("anonymize_client_ip", False)),
}
st_desired = {"interval": stats_days}
if ql.get("enabled") is not True or int(ql.get("interval") or 0) != querylog_days:
    subprocess.run(
        [
            "curl", "-fsS", "--max-time", "15", "-b", cookie,
            "-X", "POST", f"{base}/control/querylog_config",
            "-H", "Content-Type: application/json",
            "-d", json.dumps(ql_desired),
        ],
        check=True,
    )
    print(f"[adguard-dns] querylog interval={querylog_days}d")
else:
    print("[adguard-dns] querylog zaten guncel")
if int(st.get("interval") or 0) != stats_days:
    subprocess.run(
        [
            "curl", "-fsS", "--max-time", "15", "-b", cookie,
            "-X", "POST", f"{base}/control/stats_config",
            "-H", "Content-Type: application/json",
            "-d", json.dumps(st_desired),
        ],
        check=True,
    )
    print(f"[adguard-dns] stats interval={stats_days}d")
else:
    print("[adguard-dns] stats zaten guncel")

# Dogrulama: kritik alanlar
verify = subprocess.check_output(
    ["curl", "-fsS", "--max-time", "15", "-b", cookie, f"{base}/control/dns_info"],
    text=True,
)
final = json.loads(verify)
upstream = final.get("upstream_dns") or []
if not any(u.startswith("udp://127.0.0.1:") for u in upstream):
    print("[adguard-dns] HATA: UDP upstream eksik", upstream, file=sys.stderr)
    sys.exit(1)
if any(str(u).startswith("tcp://") for u in upstream):
    print("[adguard-dns] HATA: TCP upstream kaldi (localhost UDP yeter)", upstream, file=sys.stderr)
    sys.exit(1)
if int(final.get("upstream_timeout") or 0) != upstream_timeout:
    print("[adguard-dns] HATA: upstream_timeout uyusmuyor", file=sys.stderr)
    sys.exit(1)
if final.get("use_private_ptr_resolvers") is not False:
    print("[adguard-dns] HATA: use_private_ptr_resolvers hala acik", file=sys.stderr)
    sys.exit(1)
if final.get("blocked_response_ttl") != blocked_ttl:
    print("[adguard-dns] HATA: blocked_response_ttl uyusmuyor", file=sys.stderr)
    sys.exit(1)
if int(final.get("ratelimit") or 0) != ratelimit:
    print("[adguard-dns] HATA: ratelimit uyusmuyor", final.get("ratelimit"), file=sys.stderr)
    sys.exit(1)
if int(final.get("ratelimit_subnet_len_ipv4") or 0) != rate_v4:
    print("[adguard-dns] HATA: ratelimit_subnet_len_ipv4 uyusmuyor", file=sys.stderr)
    sys.exit(1)
if int(final.get("ratelimit_subnet_len_ipv6") or 0) != rate_v6:
    print("[adguard-dns] HATA: ratelimit_subnet_len_ipv6 uyusmuyor", file=sys.stderr)
    sys.exit(1)
if int(final.get("cache_size") or 0) != cache_size:
    print("[adguard-dns] HATA: cache_size uyusmuyor", final.get("cache_size"), file=sys.stderr)
    sys.exit(1)
if bool(final.get("cache_optimistic")) is not cache_optimistic:
    print("[adguard-dns] HATA: cache_optimistic uyusmuyor", final.get("cache_optimistic"), file=sys.stderr)
    sys.exit(1)
if int(final.get("cache_ttl_min") or 0) != cache_ttl_min:
    print("[adguard-dns] HATA: cache_ttl_min uyusmuyor", final.get("cache_ttl_min"), file=sys.stderr)
    sys.exit(1)
if bool(final.get("disable_ipv6")) is not aaaa_disabled:
    print("[adguard-dns] HATA: disable_ipv6 uyusmuyor", final.get("disable_ipv6"), file=sys.stderr)
    sys.exit(1)
fallback = [str(u) for u in (final.get("fallback_dns") or [])]
if "https://1.1.1.2/dns-query" not in fallback or "tls://9.9.9.9" not in fallback or "tls://dns.adguard-dns.com" not in fallback:
    print("[adguard-dns] HATA: fallback_dns DoT+DoH eksik", fallback, file=sys.stderr)
    sys.exit(1)
if any("1.1.1.1" in str(u) for u in fallback):
    print("[adguard-dns] HATA: fallback_dns hâlâ 1.1.1.1", fallback, file=sys.stderr)
    sys.exit(1)
ql_final = json.loads(
    subprocess.check_output(
        ["curl", "-fsS", "--max-time", "15", "-b", cookie, f"{base}/control/querylog_info"],
        text=True,
    )
)
st_final = json.loads(
    subprocess.check_output(
        ["curl", "-fsS", "--max-time", "15", "-b", cookie, f"{base}/control/stats_info"],
        text=True,
    )
)
if int(ql_final.get("interval") or 0) != querylog_days:
    print("[adguard-dns] HATA: querylog interval uyusmuyor", ql_final, file=sys.stderr)
    sys.exit(1)
if int(st_final.get("interval") or 0) != stats_days:
    print("[adguard-dns] HATA: stats interval uyusmuyor", st_final, file=sys.stderr)
    sys.exit(1)
print("[adguard-dns] dogrulama OK")
PY
if [[ -x "$SCRIPT_DIR/fix-config-perms.sh" ]]; then
  REMOTE_DIR="$REMOTE_DIR" bash "$SCRIPT_DIR/fix-config-perms.sh" || log "WARN: fix-config-perms"
fi
log "Tamamlandi"
