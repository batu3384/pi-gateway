#!/usr/bin/env bash
# LAN cihazlari vs AdGuard query log — DNS bypass / kapsam auditi
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REMOTE_DIR="${REMOTE_DIR:-/home/${USER}/pi-gateway}"
_PG_ENV_LIB="${SCRIPT_DIR}/../lib/env-file.sh"
PG_SCRIPT_NAME="$(basename "$0")"
# shellcheck source=../lib/env-file.sh
source "${_PG_ENV_LIB:?}"
read_remote_dotenv || { echo "[${PG_SCRIPT_NAME:-script}] HATA: .env dotenv parser hatasi" >&2; exit 1; }
# shellcheck source=../lib/adguard-api.sh
source "$SCRIPT_DIR/../lib/adguard-api.sh"
PI_IP="${PI_STATIC_IP:-}"
if [[ "${LAN_SUBNET_CIDR:-}" =~ ^([0-9]+\.[0-9]+\.[0-9]+)\.[0-9]+/[0-9]+$ ]]; then
  LAN_NET_PREFIX="${BASH_REMATCH[1]}."
elif [[ -n "$PI_IP" ]]; then
  LAN_NET_PREFIX="${PI_IP%.*}."
else
  LAN_NET_PREFIX="192.168.1."
fi
GATEWAY_IP="${LAN_GATEWAY:-${LAN_NET_PREFIX}1}"
ADGUARD_WEB_PORT="${ADGUARD_WEB_PORT:-8080}"
QUERY_LIMIT="${ADGUARD_AUDIT_QUERY_LIMIT:-4000}"
MIN_QUERIES="${ADGUARD_AUDIT_MIN_QUERIES:-3}"
MIN_COVERAGE="${ADGUARD_MIN_COVERAGE_PERCENT:-50}"
BYPASS_CHECK="${ADGUARD_COVERAGE_AUDIT_MODE:-${ADGUARD_BYPASS_CHECK:-strict}}"
AGH_ADMIN_USER="${AGH_ADMIN_USER:-admin}"
AGH_ADMIN_PASSWORD="${AGH_ADMIN_PASSWORD:-}"
MODEM_INVENTORY_PATH="${MODEM_INVENTORY_PATH:-${REMOTE_DIR}/data/modem-inventory.json}"
MODEM_INVENTORY_STALE_SEC="${MODEM_INVENTORY_STALE_SEC:-900}"
MODEM_INVENTORY_REQUIRED="${MODEM_INVENTORY_REQUIRED:-false}"
NETALERTX_RECENCY_SEC="${NETALERTX_RECENCY_SEC:-900}"
QUERY_RECENCY_SEC="${ADGUARD_AUDIT_QUERY_RECENCY_SEC:-${NETALERTX_RECENCY_SEC}}"
[[ "$MODEM_INVENTORY_STALE_SEC" =~ ^[0-9]+$ ]] || {
  echo "[${PG_SCRIPT_NAME}] HATA: MODEM_INVENTORY_STALE_SEC sayi olmali" >&2
  exit 1
}
[[ "$NETALERTX_RECENCY_SEC" =~ ^[0-9]+$ ]] || {
  echo "[${PG_SCRIPT_NAME}] HATA: NETALERTX_RECENCY_SEC sayi olmali" >&2
  exit 1
}
[[ "$QUERY_RECENCY_SEC" =~ ^[0-9]+$ ]] || {
  echo "[${PG_SCRIPT_NAME}] HATA: ADGUARD_AUDIT_QUERY_RECENCY_SEC sayi olmali" >&2
  exit 1
}
fail=0
note_fail() { echo "[FAIL] $*"; fail=1; }
note_ok() { echo "[OK] $*"; }
note_warn() { echo "[WARN] $*"; }
coverage_state_status() {
  python3 - "${ADGUARD_DNS_COVERAGE_STATE_PATH:-/var/lib/pi-gateway/dns-coverage-state.json}" <<'PY' || printf 'unknown'
import json
import sys

try:
    with open(sys.argv[1], encoding="utf-8") as fh:
        status = json.load(fh).get("status", "unknown")
except (OSError, TypeError, ValueError, json.JSONDecodeError):
    status = "unknown"
print(status)
PY
}

echo "=== DNS kapsam auditi ==="
echo "Pi=${PI_IP} gateway=${GATEWAY_IP} (ARP + son ${QUERY_LIMIT} sorgu)"

[[ -n "$PI_IP" && -n "$AGH_ADMIN_PASSWORD" ]] || {
  note_fail "PI_STATIC_IP veya AGH_ADMIN_PASSWORD eksik"
  exit 1
}

COOKIE="$(mktemp)"
trap 'rm -f "$COOKIE"' EXIT
if ! agh_login "http://127.0.0.1:${ADGUARD_WEB_PORT}" "$COOKIE" "$AGH_ADMIN_USER" "$AGH_ADMIN_PASSWORD" 3; then
  python3 - "${ADGUARD_DNS_COVERAGE_STATE_PATH:-/var/lib/pi-gateway/dns-coverage-state.json}" <<'PY' || true
import json, os, sys, tempfile
from datetime import datetime, timezone

path = sys.argv[1]
payload = {
    "ts": datetime.now(timezone.utc).isoformat(),
    "status": "unknown",
    "exit_code": 12,
    "coverage_percent": -1,
    "active_devices": 0,
    "using_pi_dns": 0,
    "verified_clients": {},
    "reported_devices": 0,
    "unverified_devices": 0,
    "low_activity_count": 0,
    "silent_count": 0,
    "conflict_count": 0,
    "querylog_truncated": False,
    "oldest_query_age_sec": -1,
    "inventory_fresh": False,
    "netalert_db_readable": False,
    "ipv6_query_clients": 0,
    "protocol_unknown": True,
    "api_login_failed": True,
}
directory = os.path.dirname(path) or "."
os.makedirs(directory, exist_ok=True)
fd, tmp = tempfile.mkstemp(prefix=".dns-coverage-", dir=directory)
with os.fdopen(fd, "w", encoding="utf-8") as fh:
    json.dump(payload, fh, ensure_ascii=False)
    fh.write("\n")
os.chmod(tmp, 0o600)
os.replace(tmp, path)
PY
  note_fail "AdGuard API login"
  exit 1
fi

export COOKIE PI_IP GATEWAY_IP LAN_NET_PREFIX LAN_SUBNET_CIDR QUERY_LIMIT MIN_QUERIES MIN_COVERAGE BYPASS_CHECK ADGUARD_WEB_PORT REMOTE_DIR MODEM_INVENTORY_PATH MODEM_INVENTORY_STALE_SEC MODEM_INVENTORY_REQUIRED MODEM_INVENTORY_ENABLED NETALERTX_RECENCY_SEC QUERY_RECENCY_SEC
set +e
python3 - <<'PY'
import ipaddress
import json, os, subprocess, sys, tempfile
from collections import Counter, defaultdict
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.environ["REMOTE_DIR"], "scripts", "lib"))
from modem_inventory import load_modem_inventory, modem_device

pi_ip = os.environ["PI_IP"]
gateway = os.environ["GATEWAY_IP"]
lan_prefix = os.environ["LAN_NET_PREFIX"]
_cidr_raw = os.environ.get("LAN_SUBNET_CIDR", "").strip()
try:
    lan_net = ipaddress.ip_network(_cidr_raw, strict=False) if _cidr_raw else None
except ValueError:
    lan_net = None

def in_lan(ip_str):
    if lan_net is not None and lan_net.version == 4:
        try:
            addr = ipaddress.ip_address(ip_str)
            return addr.version == 4 and addr in lan_net
        except ValueError:
            return False
    return ip_str.startswith(lan_prefix)

query_limit = int(os.environ["QUERY_LIMIT"])
min_queries = int(os.environ["MIN_QUERIES"])
min_cov = int(os.environ["MIN_COVERAGE"])
bypass_check = os.environ.get("BYPASS_CHECK", "strict")
port = os.environ["ADGUARD_WEB_PORT"]
cookie_file = os.environ["COOKIE"]
modem_path = os.environ["MODEM_INVENTORY_PATH"]
modem_stale_sec = int(os.environ["MODEM_INVENTORY_STALE_SEC"])
modem_required = (
    os.environ.get("MODEM_INVENTORY_REQUIRED", "false") == "true"
    or os.environ.get("MODEM_INVENTORY_ENABLED", "false") == "true"
)
netalert_recency_sec = int(os.environ["NETALERTX_RECENCY_SEC"])
query_recency_sec = int(os.environ["QUERY_RECENCY_SEC"])

def curl_api(path):
    return subprocess.check_output(
        ["curl", "-fsS", "--max-time", "15", "-b", cookie_file, f"http://127.0.0.1:{port}{path}"],
        text=True,
    )

def parse_neigh():
    online, idle, macs, ipv6_fresh, ipv6_stale = set(), set(), {}, {}, {}
    try:
        lines = subprocess.check_output(["ip", "neigh", "show"], text=True).splitlines()
    except (OSError, subprocess.CalledProcessError):
        return online, idle, macs, ipv6_fresh, ipv6_stale
    for line in lines:
        parts = line.split()
        if len(parts) < 2:
            continue
        ip, state = parts[0], parts[-1]
        if state in ("FAILED", "INCOMPLETE") or "dev" not in parts:
            continue
        idx = parts.index("dev") + 1
        if idx >= len(parts) or parts[idx].startswith(("docker", "br-", "veth", "tailscale", "lo")):
            continue
        llmac = ""
        if "lladdr" in parts:
            ll_idx = parts.index("lladdr") + 1
            if ll_idx < len(parts):
                llmac = parts[ll_idx].lower()
        if ":" in ip and llmac:
            try:
                v6_canon = str(ipaddress.ip_address(ip))
                if state in ("REACHABLE", "DELAY"):
                    ipv6_fresh[v6_canon] = llmac
                elif state in ("STALE", "PROBE"):
                    ipv6_stale[v6_canon] = llmac
            except ValueError:
                pass
            continue
        if not in_lan(ip) or ip in (pi_ip, gateway):
            continue
        if llmac:
            macs[ip] = llmac
        if state in ("REACHABLE", "DELAY"):
            online.add(ip)
        elif state in ("STALE", "PROBE"):
            idle.add(ip)
    return online, idle, macs, ipv6_fresh, ipv6_stale

now_ts = datetime.now(timezone.utc).timestamp()
state_path = os.environ.get(
    "ADGUARD_DNS_COVERAGE_STATE_PATH",
    "/var/lib/pi-gateway/dns-coverage-state.json",
)
cache_path = os.environ.get("ADGUARD_DNS_COVERAGE_CACHE_PATH") or os.path.join(
    os.path.dirname(state_path) or ".",
    "dns-coverage-cache.json",
)
ipv6_cache_ttl_sec = int(os.environ.get("ADGUARD_IPV6_CACHE_TTL_SEC", "86400"))
traffic_window_sec = int(os.environ.get("ADGUARD_TRAFFIC_WINDOW_SEC", "21600"))
traffic_bypass_bytes = int(os.environ.get("ADGUARD_AUDIT_TRAFFIC_BYPASS_MB", "10")) * 1024 * 1024

def _atomic_write_json(path, payload, prefix):
    tmp_path = None
    try:
        directory = os.path.dirname(path) or "."
        os.makedirs(directory, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(prefix=prefix, dir=directory)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, sort_keys=False)
            fh.write("\n")
        # Device evidence is private; gateway-state exports only aggregate counts.
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
    except OSError as exc:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        raise OSError(f"JSON yazilamadi ({path}): {exc}") from exc

def write_error_state(reason):
    payload = {
        "ts": datetime.fromtimestamp(now_ts, timezone.utc).isoformat(),
        "status": "unknown",
        "exit_code": 12,
        "coverage_percent": -1,
        "active_devices": 0,
        "using_pi_dns": 0,
        "verified_clients": {},
        "reported_devices": 0,
        "modem_connected_devices": 0,
        "modem_inventory_complete": False,
        "unverified_devices": 0,
        "traffic_bypass_suspect_count": 0,
        "low_activity_count": 0,
        "silent_count": 0,
        "conflict_count": 0,
        "querylog_truncated": False,
        "oldest_query_age_sec": -1,
        "inventory_fresh": False,
        "netalert_db_readable": False,
        "ipv6_query_clients": 0,
        "protocol_unknown": True,
        "audit_error": str(reason)[:240],
    }
    try:
        _atomic_write_json(state_path, payload, ".dns-coverage-")
    except OSError:
        pass

def load_coverage_cache():
    data = {"ipv6_macs": {}, "mac_bytes": {}, "ip_mac_since": {}}
    try:
        with open(cache_path, encoding="utf-8") as fh:
            raw = json.load(fh)
        if isinstance(raw, dict):
            if isinstance(raw.get("ipv6_macs"), dict):
                data["ipv6_macs"] = raw["ipv6_macs"]
            if isinstance(raw.get("mac_bytes"), dict):
                data["mac_bytes"] = raw["mac_bytes"]
            if isinstance(raw.get("ip_mac_since"), dict):
                data["ip_mac_since"] = raw["ip_mac_since"]
    except (OSError, ValueError, TypeError):
        pass
    return data

def save_coverage_cache(cache_data):
    try:
        _atomic_write_json(cache_path, cache_data, ".dns-coverage-cache.")
    except OSError:
        pass

def _is_mac_literal(text):
    parts = text.split(":")
    return len(parts) == 6 and all(len(p) == 2 and all(c in "0123456789abcdefABCDEF" for c in p) for p in parts)

try:
    online_ips, idle_ips, neigh_macs, ipv6_fresh_macs, ipv6_stale_macs = parse_neigh()
    ipv6_neigh_macs = {**ipv6_stale_macs, **ipv6_fresh_macs}

    modem = load_modem_inventory(modem_path, modem_stale_sec)
    modem["ips"] = {
        ip for ip in modem.get("ips", set())
        if in_lan(ip) and ip not in (pi_ip, gateway)
    }
    modem_collection = modem.get("collection") if isinstance(modem.get("collection"), dict) else {}
    modem_complete = modem_collection.get("all_clients_complete") is not False

    def mac_for(ip):
        neighbor = neigh_macs.get(ip)
        router = modem["mac_by_ip"].get(ip) if modem["fresh"] else None
        if router and neighbor and router != neighbor:
            return "?"
        return neighbor or router or "?"

    conflicts = {ip for ip in modem["ips"] & neigh_macs.keys() if modem["fresh"] and mac_for(ip) == "?"}
    ipv4_by_mac = {mac_for(ip): ip for ip in modem["ips"] | neigh_macs.keys() if mac_for(ip) != "?"}

    coverage_cache = load_coverage_cache()
    cached_ipv6_macs = {}
    for v6_raw, entry in list(coverage_cache["ipv6_macs"].items()):
        if not isinstance(entry, dict):
            coverage_cache["ipv6_macs"].pop(v6_raw, None)
            continue
        mac_val = str(entry.get("mac") or "").lower()
        ts_val = entry.get("ts")
        if not mac_val or not isinstance(ts_val, (int, float)):
            coverage_cache["ipv6_macs"].pop(v6_raw, None)
            continue
        if 0 <= now_ts - ts_val <= ipv6_cache_ttl_sec:
            cached_ipv6_macs[v6_raw] = mac_val
        else:
            coverage_cache["ipv6_macs"].pop(v6_raw, None)

    for v6_addr, mac_val in ipv6_fresh_macs.items():
        cached_ipv6_macs[v6_addr] = mac_val
        coverage_cache["ipv6_macs"][v6_addr] = {"mac": mac_val, "ts": now_ts}

    for v6_addr, mac_val in ipv6_stale_macs.items():
        if v6_addr in ipv6_fresh_macs:
            continue
        existing = coverage_cache["ipv6_macs"].get(v6_addr)
        if not isinstance(existing, dict) or existing.get("mac") != mac_val:
            cached_ipv6_macs[v6_addr] = mac_val
            coverage_cache["ipv6_macs"][v6_addr] = {"mac": mac_val, "ts": now_ts}
        else:
            cached_ipv6_macs[v6_addr] = mac_val

    modem_fetched_at = str(modem.get("fetched_at") or "").strip() if modem["fresh"] else ""
    modem_fetched_ts = now_ts
    if modem_fetched_at:
        try:
            parsed_fa = datetime.fromisoformat(modem_fetched_at.replace("Z", "+00:00"))
            if parsed_fa.tzinfo is not None:
                modem_fetched_ts = parsed_fa.timestamp()
        except ValueError:
            pass

    traffic_delta_by_ip = {}
    online_duration_by_ip = {}
    prev_mac_bytes = coverage_cache["mac_bytes"]
    next_mac_bytes = {
        m: e for m, e in prev_mac_bytes.items()
        if isinstance(e, dict) and isinstance(e.get("ts"), (int, float)) and 0 <= now_ts - e["ts"] <= traffic_window_sec
    }
    if modem["fresh"]:
        for dev in modem.get("devices") or []:
            ip_val = str(dev.get("ip") or "")
            mac_val = str(dev.get("mac") or "").lower()
            if not ip_val or not in_lan(ip_val) or ip_val in (pi_ip, gateway):
                continue
            dur = dev.get("online_duration_sec")
            if isinstance(dur, (int, float)) and not isinstance(dur, bool) and dur >= 0:
                online_duration_by_ip[ip_val] = int(dur)
            if not mac_val:
                continue
            rx_b = dev.get("rx_bytes")
            tx_b = dev.get("tx_bytes")
            if rx_b is not None or tx_b is not None:
                try:
                    total_b = max(0, int(rx_b or 0)) + max(0, int(tx_b or 0))
                except (TypeError, ValueError):
                    total_b = None
                if total_b is not None:
                    prev_entry = prev_mac_bytes.get(mac_val)
                    if (
                        modem_fetched_at
                        and isinstance(prev_entry, dict)
                        and prev_entry.get("fetched_at") == modem_fetched_at
                        and isinstance(prev_entry.get("bytes"), (int, float))
                        and int(prev_entry["bytes"]) == total_b
                    ):
                        # Same modem snapshot re-read: preserve idempotent delta from prev_bytes.
                        pb = prev_entry.get("prev_bytes")
                        pts = prev_entry.get("prev_ts")
                        if (
                            isinstance(pb, (int, float))
                            and isinstance(pts, (int, float))
                            and 0 <= modem_fetched_ts - pts <= traffic_window_sec
                            and total_b >= int(pb)
                        ):
                            traffic_delta_by_ip[ip_val] = total_b - int(pb)
                        next_mac_bytes[mac_val] = prev_entry
                    elif (
                        isinstance(prev_entry, dict)
                        and isinstance(prev_entry.get("bytes"), (int, float))
                        and isinstance(prev_entry.get("ts"), (int, float))
                        and 0 <= modem_fetched_ts - prev_entry["ts"] <= traffic_window_sec
                        and total_b >= int(prev_entry["bytes"])
                    ):
                        traffic_delta_by_ip[ip_val] = total_b - int(prev_entry["bytes"])
                        next_mac_bytes[mac_val] = {
                            "bytes": total_b,
                            "ts": modem_fetched_ts,
                            "fetched_at": modem_fetched_at,
                            "prev_bytes": int(prev_entry["bytes"]),
                            "prev_ts": prev_entry["ts"],
                            "prev_fetched_at": str(prev_entry.get("fetched_at") or ""),
                        }
                    else:
                        next_mac_bytes[mac_val] = {
                            "bytes": total_b,
                            "ts": modem_fetched_ts,
                            "fetched_at": modem_fetched_at,
                        }
            v6_raw = str(dev.get("ipv6") or "").strip()
            if v6_raw:
                try:
                    v6_canon = str(ipaddress.ip_address(v6_raw))
                    existing_v6 = coverage_cache["ipv6_macs"].get(v6_canon)
                    is_active_v6 = ip_val in online_ips or traffic_delta_by_ip.get(ip_val, 0) > 0
                    if (
                        not isinstance(existing_v6, dict)
                        or existing_v6.get("mac") != mac_val
                        or is_active_v6
                    ):
                        coverage_cache["ipv6_macs"][v6_canon] = {"mac": mac_val, "ts": now_ts}
                    cached_ipv6_macs[v6_canon] = mac_val
                except ValueError:
                    pass
    coverage_cache["mac_bytes"] = next_mac_bytes

    if len(coverage_cache["ipv6_macs"]) > 512:
        newest = sorted(
            coverage_cache["ipv6_macs"].items(),
            key=lambda item: float((item[1] or {}).get("ts") or 0),
            reverse=True,
        )[:512]
        coverage_cache["ipv6_macs"] = dict(newest)

    # Track IP->MAC ownership transitions so queries from a prior IP holder are not credited to a new device.
    prev_ip_mac = coverage_cache["ip_mac_since"]
    next_ip_mac = {}
    ip_owner_since = {}
    for ip_val in modem["ips"] | neigh_macs.keys():
        cur_mac = mac_for(ip_val)
        if cur_mac == "?":
            continue
        prev = prev_ip_mac.get(ip_val)
        if isinstance(prev, dict) and prev.get("mac") == cur_mac and isinstance(prev.get("since_ts"), (int, float)):
            next_ip_mac[ip_val] = prev
            ip_owner_since[ip_val] = float(prev["since_ts"])
        elif isinstance(prev, dict) and prev.get("mac") and prev.get("mac") != cur_mac:
            dur = online_duration_by_ip.get(ip_val)
            changed_since = max(float(prev.get("ts") or now_ts), now_ts - dur) if dur is not None else now_ts
            next_ip_mac[ip_val] = {"mac": cur_mac, "since_ts": changed_since, "ts": now_ts}
            ip_owner_since[ip_val] = changed_since
        else:
            dur = online_duration_by_ip.get(ip_val)
            init_since = (now_ts - dur) if dur is not None else 0.0
            next_ip_mac[ip_val] = {"mac": cur_mac, "since_ts": init_since, "ts": now_ts}
            if dur is not None:
                ip_owner_since[ip_val] = init_since
    coverage_cache["ip_mac_since"] = next_ip_mac

    def load_tailscale_lan_map():
        """Map online direct-LAN Tailscale peer IPs (100.x / fd7a::) to their verified LAN IPv4."""
        ts_map = {}
        try:
            raw = subprocess.check_output(
                ["tailscale", "status", "--json"],
                text=True,
                timeout=5,
                stderr=subprocess.DEVNULL,
            )
            data = json.loads(raw)
        except (OSError, subprocess.SubprocessError, json.JSONDecodeError, TypeError):
            return ts_map
        peers = data.get("Peer") if isinstance(data, dict) else None
        if not isinstance(peers, dict):
            return ts_map
        for peer in peers.values():
            if not isinstance(peer, dict) or peer.get("Online") is not True:
                continue
            cur = str(peer.get("CurAddr") or "").strip()
            if not cur:
                continue
            if cur.startswith("[") and "]:" in cur:
                host = cur[1:cur.index("]:")]
            elif cur.count(":") == 1:
                host = cur.rsplit(":", 1)[0]
            else:
                continue
            try:
                addr = ipaddress.ip_address(host)
            except ValueError:
                continue
            lan_v4 = None
            if addr.version == 4:
                cand = str(addr)
                if in_lan(cand) and cand not in (pi_ip, gateway):
                    lan_v4 = cand
            elif addr.version == 6:
                mac6 = ipv6_neigh_macs.get(str(addr))
                if mac6:
                    cand = ipv4_by_mac.get(mac6)
                    if cand and in_lan(cand) and cand not in (pi_ip, gateway):
                        lan_v4 = cand
            if not lan_v4 or lan_v4 in conflicts:
                continue
            ts_ips = peer.get("TailscaleIPs")
            if not isinstance(ts_ips, list):
                continue
            for ts_raw in ts_ips:
                try:
                    ts_canon = str(ipaddress.ip_address(str(ts_raw).strip()))
                except ValueError:
                    continue
                ts_map[ts_canon] = lan_v4
        return ts_map

    ts_to_v4 = load_tailscale_lan_map()

    def load_names():
        agh_ip, agh_mac, agh_v6_to_v4 = {}, {}, {}
        try:
            clients_data = json.loads(curl_api("/control/clients"))
            if isinstance(clients_data, dict):
                for bucket in ("clients", "auto_clients"):
                    for client in clients_data.get(bucket) or []:
                        if not isinstance(client, dict):
                            continue
                        name = (client.get("name") or "").strip()
                        client_v4s = []
                        client_v6s = []
                        client_macs = set()
                        for ident in client.get("ids") or []:
                            ident = str(ident).strip()
                            try:
                                parsed = ipaddress.ip_address(ident)
                                if parsed.version == 4 and in_lan(str(parsed)):
                                    client_v4s.append(str(parsed))
                                elif parsed.version == 6:
                                    client_v6s.append(str(parsed))
                            except ValueError:
                                if _is_mac_literal(ident):
                                    client_macs.add(ident.lower())
                            if not name:
                                continue
                            if ident.count(".") == 3:
                                agh_ip.setdefault(ident, name)
                            elif ":" in ident:
                                agh_mac.setdefault(ident.lower(), name)
                        if len(client_v4s) == 1:
                            cand_v4 = client_v4s[0]
                            cur_mac = mac_for(cand_v4)
                            mac_ok = (
                                cand_v4 not in conflicts
                                and (not client_macs or cur_mac == "?" or cur_mac in client_macs)
                            )
                            if mac_ok:
                                for v6 in client_v6s:
                                    known_v6_mac = ipv6_neigh_macs.get(v6) or cached_ipv6_macs.get(v6)
                                    if known_v6_mac and cur_mac != "?" and known_v6_mac != cur_mac:
                                        continue
                                    agh_v6_to_v4.setdefault(v6, cand_v4)
                        ip = str(client.get("ip") or "").strip()
                        if name and ip.count(".") == 3:
                            agh_ip.setdefault(ip, name)
        except (subprocess.CalledProcessError, json.JSONDecodeError, TypeError):
            pass
        db_ip, db_mac, netalert_seen = {}, {}, {}
        db_readable = False
        db = os.environ.get("NETALERTX_DB") or os.path.join(os.environ.get("REMOTE_DIR", ""), "data/netalertx/db/app.db")
        if (os.environ.get("ENABLE_NETALERTX") or "true") == "true" and os.path.isfile(db):
            try:
                import sqlite3
                con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
                db_cols = {row[1] for row in con.execute("PRAGMA table_info(Devices)")}
                last_seen_column = "devLastConnection" if "devLastConnection" in db_cols else "NULL"
                for ip, name, mac, last_seen in con.execute(
                    f"SELECT devLastIP, devName, devMac, {last_seen_column} FROM Devices"
                ):
                    name = (name or "").strip()
                    if ip and name and not mac:
                        db_ip[ip] = name
                    if mac and name:
                        db_mac[mac.lower()] = name
                    if not ip or not in_lan(ip) or ip in (pi_ip, gateway) or ip in conflicts:
                        continue
                    if mac and mac_for(ip) not in ("?", mac.lower()):
                        continue
                    if ip and last_seen:
                        ts = None
                        try:
                            seen_value = float(last_seen)
                            ts = seen_value / 1000 if seen_value > 100000000000 else seen_value
                        except (TypeError, ValueError):
                            txt = str(last_seen).strip()
                            if txt:
                                now_cmp = datetime.now(timezone.utc).timestamp()
                                try:
                                    parsed_dt = datetime.fromisoformat(txt.replace("Z", "+00:00"))
                                    if parsed_dt.tzinfo is None:
                                        ts_local = parsed_dt.timestamp()
                                        ts_utc = parsed_dt.replace(tzinfo=timezone.utc).timestamp()
                                        cands = [c for c in (ts_utc, ts_local) if c <= now_cmp + 300]
                                        ts = min(cands, key=lambda c: abs(now_cmp - c)) if cands else min(ts_utc, ts_local)
                                    else:
                                        ts = parsed_dt.timestamp()
                                except ValueError:
                                    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
                                        try:
                                            parsed_dt = datetime.strptime(txt, fmt)
                                            ts_local = parsed_dt.timestamp()
                                            ts_utc = parsed_dt.replace(tzinfo=timezone.utc).timestamp()
                                            cands = [c for c in (ts_utc, ts_local) if c <= now_cmp + 300]
                                            ts = min(cands, key=lambda c: abs(now_cmp - c)) if cands else min(ts_utc, ts_local)
                                            break
                                        except ValueError:
                                            pass
                        if ts is not None:
                            prev_ts = netalert_seen.get(ip)
                            if prev_ts is None or ts > prev_ts:
                                netalert_seen[ip] = ts
                con.close()
                db_readable = True
            except Exception:
                pass
        return agh_ip, agh_mac, agh_v6_to_v4, db_ip, db_mac, netalert_seen, db_readable

    agh_ip, agh_mac, agh_v6_to_v4, db_ip, db_mac, netalert_seen, netalert_db_readable = load_names()

    def host_label(ip):
        if ip in conflicts:
            return " [MAC uyuşmazlığı]"
        mac = mac_for(ip).lower()
        record = modem_device(modem, mac, ip)
        name = (
            record.get("name") or record.get("label")
            or db_mac.get(mac)
            or agh_mac.get(mac)
            or ((db_ip.get(ip) or agh_ip.get(ip)) if mac == "?" else "")
            or ""
        )
        metadata = []
        if record.get("source"):
            metadata.append(f"source={record['source']}")
        if record.get("confidence"):
            metadata.append(f"confidence={record['confidence']}")
        if record.get("privacy_mac"):
            metadata.append("privacy_mac=true")
        if record.get("last_seen"):
            metadata.append(f"last_seen={record['last_seen']}")
        suffix = f" [{','.join(metadata)}]" if metadata else ""
        return f" {name}{suffix}" if name else suffix

    def seen_label(ip):
        seen = netalert_seen.get(ip)
        if seen is None:
            return "last_seen=?"
        return f"last_seen={max(0, int(now_ts - seen))}s"

    ql = json.loads(curl_api(f"/control/querylog?older_than=&limit={query_limit}"))
    if not isinstance(ql, dict) or not isinstance(ql.get("data", []), list):
        raise ValueError("AdGuard querylog response malformed")
    ql_rows = ql.get("data", [])
    # Persist updated cache only after AdGuard querylog succeeds so failed runs never consume traffic baselines.
    save_coverage_cache(coverage_cache)

    clients, blocked = Counter(), Counter()
    protocols = defaultdict(Counter)
    ipv6_query_clients = Counter()
    oldest_query_age_sec = -1

    def _row_age_sec(row):
        raw_time = row.get("time") or row.get("timestamp")
        if not raw_time:
            return None
        try:
            stamp = datetime.fromisoformat(str(raw_time).replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                return None
            return now_ts - stamp.timestamp()
        except (TypeError, ValueError, OverflowError, OSError):
            return None

    def query_is_recent(row):
        age = _row_age_sec(row)
        return age is not None and 0 <= age <= query_recency_sec

    if ql_rows:
        last_age = _row_age_sec(ql_rows[-1])
        if last_age is not None and last_age >= 0:
            oldest_query_age_sec = int(last_age)
    querylog_truncated = bool(
        len(ql_rows) >= query_limit and 0 <= oldest_query_age_sec < query_recency_sec
    )

    tailscale_mapped = Counter()
    for row in ql_rows:
        if not isinstance(row, dict):
            continue
        row_age = _row_age_sec(row)
        if row_age is None or not (0 <= row_age <= query_recency_sec):
            continue
        row_ts = now_ts - row_age
        ip = str(row.get("client_ip") or row.get("client") or "")
        try:
            parsed_ip = ipaddress.ip_address(ip)
        except ValueError:
            parsed_ip = None
        via_tailscale = False
        canon = str(parsed_ip) if parsed_ip is not None else ip
        if canon in ts_to_v4:
            ip = ts_to_v4[canon]
            via_tailscale = True
            tailscale_mapped[(ip, canon)] += 1
        elif parsed_ip is not None and parsed_ip.version == 6:
            canon6 = str(parsed_ip)
            ipv6_query_clients[canon6] += 1
            mac6 = ipv6_neigh_macs.get(canon6) or cached_ipv6_macs.get(canon6)
            mapped_v4 = ipv4_by_mac.get(mac6) if mac6 else agh_v6_to_v4.get(canon6)
            if not mapped_v4 or mapped_v4 in conflicts:
                continue
            ip = mapped_v4
        if not in_lan(ip) or ip in (pi_ip, gateway):
            continue
        owner_since = ip_owner_since.get(ip)
        if owner_since and row_ts < owner_since - 30:
            continue
        joined_dur = online_duration_by_ip.get(ip)
        if joined_dur is not None and row_age > joined_dur + 30:
            continue
        clients[ip] += 1
        proto = str(
            row.get("client_proto")
            or row.get("protocol")
            or row.get("proto")
            or "api-unknown"
        )
        if via_tailscale:
            proto = "tailscale" if proto == "api-unknown" else f"tailscale+{proto}"
        protocols[ip][proto] += 1
        reason = str(row.get("reason", ""))
        if reason and reason not in ("NotFilteredNotFound", "NotFilteredWhiteList"):
            blocked[ip] += 1

    query_ips = set(clients)
    observed_ips = online_ips | idle_ips
    traffic_active_ips = {ip for ip, delta in traffic_delta_by_ip.items() if delta > 0}
    recent_netalert_ips = {
        ip for ip, seen in netalert_seen.items()
        if 0 <= now_ts - seen <= netalert_recency_sec
    }
    snapshot_ips = set(modem["ips"])
    if modem["fresh"]:
        modem_ips = snapshot_ips
        active_ips = modem_ips & (online_ips | query_ips | recent_netalert_ips | traffic_active_ips)
        unknown_ips = sorted(online_ips - modem_ips)
        departed_query_ips = sorted((query_ips - modem_ips) - online_ips)
        stale_ips = sorted(
            ip for ip in (modem_ips | idle_ips)
            if ip not in active_ips and ip not in recent_netalert_ips
        )
    else:
        modem_ips = set()
        active_ips = online_ips | query_ips | recent_netalert_ips
        unknown_ips = []
        departed_query_ips = []
        stale_ips = sorted(
            ip for ip in (snapshot_ips | idle_ips)
            if clients.get(ip, 0) == 0 and ip not in recent_netalert_ips
        )

    using_ips = {ip for ip in active_ips - conflicts if clients.get(ip, 0) >= min_queries}
    low = sorted(ip for ip in active_ips if 0 < clients.get(ip, 0) < min_queries)
    possible_bypass = sorted(ip for ip in active_ips if clients.get(ip, 0) == 0)
    unverified = sorted(active_ips - using_ips)
    report_ips = observed_ips | modem_ips | query_ips | recent_netalert_ips
    total = len(report_ips)
    using = len(using_ips)
    strict_total = len(active_ips)
    strict_cov = round(100 * using / strict_total) if strict_total else -1
    cov = f"%{strict_cov}" if strict_total else "bilinmiyor"

    if modem["fresh"]:
        inventory_state = f"fresh ({modem['age']}s)"
    elif modem["present"]:
        inventory_state = f"stale ({modem['age']}s > {modem_stale_sec}s)"
    else:
        inventory_state = "missing"
    print(f"Modem envanter: {inventory_state} — {modem_path}")
    lan = modem.get("lan_dhcp") if modem.get("fresh") else {}
    if lan.get("dns1"):
        print(
            "Modem panel DHCP "
            f"DNS1={lan.get('dns1')} DNS2={lan.get('dns2') or '-'} "
            f"lease={lan.get('lease_sec')}s relay={lan.get('relay_enable')}"
        )
        if lan.get("dns1") != pi_ip:
            print(f"  [WARN] panel DNS1 {lan.get('dns1')} != Pi {pi_ip}")
        if lan.get("relay_enable"):
            print("  [WARN] DHCP relay açık; gerçek DHCP teklifini kontrol et")
    print(f"LAN cihaz (ARP, gateway haric): {total} (REACHABLE/DELAY: {len(online_ips)}, idle STALE: {len(idle_ips)}, modem bagli: {len(modem_ips)})")
    if report_ips:
        print("  " + ", ".join(f"{ip}{host_label(ip)}" for ip in sorted(report_ips)))
    print(f"Pi DNS dogrulanan (>={min_queries} sorgu, stale haric): {using}/{strict_total} ({cov}) | rapor: {using}/{total}")
    for ip in sorted(using_ips):
        proto = ",".join(sorted(protocols[ip])) or "api-unknown"
        print(f"  [USING_PI_DNS] {ip}{host_label(ip)} ({seen_label(ip)}): {clients[ip]} sorgu, {blocked.get(ip, 0)} engel, protokol={proto}")
    traffic_suspects = sorted(
        ip for ip in unverified
        if traffic_delta_by_ip.get(ip, 0) >= traffic_bypass_bytes
    )
    for ip in low:
        delta_mb = traffic_delta_by_ip.get(ip, 0) / (1024 * 1024)
        extra = f", +{delta_mb:.1f} MB trafik" if delta_mb >= 1.0 else ""
        print(f"  [POSSIBLE_BYPASS] {ip}{host_label(ip)} ({mac_for(ip)}, {seen_label(ip)}): {clients[ip]} sorgu — esik altinda{extra}")
    for ip in possible_bypass:
        delta_mb = traffic_delta_by_ip.get(ip, 0) / (1024 * 1024)
        extra = f", +{delta_mb:.1f} MB trafik" if delta_mb >= 1.0 else ""
        print(f"  [POSSIBLE_BYPASS] {ip}{host_label(ip)} ({mac_for(ip)}, {seen_label(ip)}): aktif gorunuyor, Pi DNS sorgusu yok{extra}")
    for ip in traffic_suspects:
        delta_mb = traffic_delta_by_ip[ip] / (1024 * 1024)
        print(f"  [TRAFFIC_BYPASS_SUSPECT] {ip}{host_label(ip)} ({mac_for(ip)}): +{delta_mb:.1f} MB trafik, yalniz {clients.get(ip, 0)} Pi DNS sorgusu")
    for ip in stale_ips:
        print(f"  [STALE] {ip}{host_label(ip)} ({mac_for(ip)}, {seen_label(ip)}): aktiflik kaniti yok")
    for ip in unknown_ips:
        print(f"  [UNKNOWN] {ip}{host_label(ip)} ({mac_for(ip)}, {seen_label(ip)}): modem snapshot'ta yok")
    for ip in departed_query_ips:
        print(f"  [RECENT_DEPARTED] {ip}{host_label(ip)} ({mac_for(ip)}, {seen_label(ip)}): son sorguda Pi DNS kullandi, modemde artik aktif degil")
    for (lan_ip, ts_ip), cnt in sorted(tailscale_mapped.items()):
        print(f"  [TAILSCALE_PI_DNS] {lan_ip}{host_label(lan_ip)} <- {ts_ip}: {cnt} sorgu")
    if ipv6_query_clients:
        print(
            "  [IPV6_DNS_QUERY] "
            + ", ".join(f"{ip} ({count} sorgu)" for ip, count in sorted(ipv6_query_clients.items()))
        )
    else:
        print("  [UNKNOWN] IPv6 istemci query logu görünmedi; RDNSS kaynağı ayrı doğrulanmalı")
    protocol_unknown = any("api-unknown" in values for values in protocols.values())
    if protocol_unknown:
        print("  [UNKNOWN] AdGuard query log protokol alanı vermiyor; DoH/DoT/DoQ sonucu bu API'den çıkarılamaz")
    if (os.getenv("ENABLE_NETALERTX") or "false") == "true" and not netalert_db_readable:
        print("  [UNKNOWN] NetAlertX app.db okunamadi; online cihaz/isim kaniti eksik")

    print("")
    print("=== Olası nedenler (modem DNS tek basina yetmez) ===")
    print("  1. Modemde WAN DNS degil LAN/DHCP DNS ayarlanmali")
    print("  2. Paneldeki DNS ayarlarını istemciye verilen DHCP teklifiyle karşılaştır")
    print("  3. Cihazlar eski DHCP lease — Wi-Fi kapat/ac veya reboot")
    print("  4. Android Ozel DNS / iOS Private Relay kapali olmali")
    print("  5. IPv6 DNS (modem RDNSS) Pi yerine baska sunucu verebilir")
    print("  6. TV/konsol sabit DNS kullanabilir — elle Pi IP gir")
    print("  7. [POSSIBLE_BYPASS] yalnızca ARP/query kaniti var; modem snapshot yoksa kesin bypass denmez")
    print("  8. DoT (853) — modem filtre veya Android Ozel DNS kapali")
    print("  9. Tarayici Secure DNS — Mac/PC make mac-dns; canary use-application-dns.net engelli olmali")
    print("")
    if unverified:
        print("=== DNS kullanımı henüz doğrulanamayan cihazlar ===")
        for ip in unverified:
            print(f"  * {ip}{host_label(ip)}: Wi-Fi kapat/ac veya reboot; DNS elle {pi_ip}")
        print("  * Android: Ayarlar → Ag → Ozel DNS → Kapali")
        print("  * iOS: Ayarlar → Apple ID → iCloud → Ozel Relay kapali")
        print("  * Mac: make mac-dns")
    print("")
    print("=== Cozum secenekleri ===")
    print("  A) Modem: DHCP DNS1={} DNS2=BOS + tum cihaz reboot".format(pi_ip))
    print("  B) NETWORK_MODE=adguard-dhcp — ZTE H3600P'te DENEME (relay DISCOVER yutuyor); baska modem + UFW UDP/67")
    print("  C) Ethernet+WiFi: kablolu NIC public DNS WAN :53 drop keser — Mac: make mac-dns")
    print("  D) IPv6: radvd 3–4s + modem LL lifetime 0; modem RA 900s last-RA. Anlamazsa make mac-dns")

    def write_state(status, exit_code):
        payload = {
            "ts": datetime.fromtimestamp(now_ts, timezone.utc).isoformat(),
            "status": status,
            "exit_code": exit_code,
            "coverage_percent": strict_cov,
            "active_devices": strict_total,
            "using_pi_dns": using,
            "verified_clients": {ip: mac_for(ip) for ip in sorted(using_ips) if mac_for(ip) != "?"},
            "reported_devices": total,
            "modem_connected_devices": len(modem_ips),
            "modem_inventory_complete": bool(modem_complete),
            "unverified_devices": len(unverified),
            "traffic_bypass_suspect_count": len(traffic_suspects),
            "low_activity_count": len(low),
            "silent_count": len(possible_bypass),
            "conflict_count": len(conflicts & active_ips),
            "querylog_truncated": bool(querylog_truncated),
            "oldest_query_age_sec": oldest_query_age_sec,
            "inventory_fresh": bool(modem["fresh"]),
            "netalert_db_readable": bool(netalert_db_readable),
            "ipv6_query_clients": len(ipv6_query_clients),
            "protocol_unknown": bool(protocol_unknown),
        }
        try:
            _atomic_write_json(state_path, payload, ".dns-coverage-")
        except OSError as exc:
            sys.exit(f"DNS coverage state yazilamadi: {exc}")

    def finish(status, exit_code):
        write_state(status, exit_code)
        sys.exit(exit_code)

    if bypass_check == "off":
        print("COVERAGE_OK")
        finish("off", 0)
    if not strict_total:
        print("COVERAGE_UNKNOWN: no active devices")
        finish("unknown", 12)
    inventory_unknown = modem_required and not modem["fresh"]
    if inventory_unknown:
        print("COVERAGE_UNKNOWN: modem snapshot missing or stale")
        finish("unknown", 12)
    if modem_required and modem["fresh"] and not modem_complete:
        print("COVERAGE_UNKNOWN: modem inventory incomplete (all_clients_complete=false)")
        finish("unknown", 12)
    if conflicts & active_ips:
        print("COVERAGE_UNKNOWN: modem and neighbor MAC addresses disagree")
        finish("unknown", 12)
    if modem_required and modem["fresh"] and unknown_ips:
        print("UNKNOWN_DEVICES:" + ",".join(unknown_ips))
        finish("unknown", 12)
    if strict_total and strict_cov < min_cov:
        print(f"COVERAGE_FAIL:{strict_cov}")
        finish("warn" if bypass_check == "warn" else "fail", 10)
    if unverified:
        print("MISSING_DEVICES:" + ",".join(unverified))
        finish("warn" if bypass_check == "warn" else "fail", 11)
    if protocol_unknown:
        # AdGuard API protokol alani vermediginde bilerek ok kalir (contract invariant)
        print("COVERAGE_OK")
        finish("ok", 0)
    print("COVERAGE_OK")
    finish("ok", 0)
except SystemExit:
    raise
except Exception as exc:
    write_error_state(exc)
    print(f"COVERAGE_UNKNOWN: audit runtime error: {exc}", file=sys.stderr)
    sys.exit(12)
PY
rc=$?
set -e
case "$rc" in
  0)
    case "$(coverage_state_status)" in
      ok)
        note_ok "DNS kapsami yeterli"
        ;;
      off)
        note_ok "DNS bypass kontrolu kapali (off)"
        ;;
      warn)
        note_warn "DNS kapsami PASS degil — evidence WARN (protokol/bypass kaniti eksik olabilir)"
        ;;
      fail)
        note_fail "DNS kapsami FAIL — state/exit kodu uyumsuz"
        ;;
      *)
        note_warn "DNS kapsami sonucu UNKNOWN — coverage state okunamadi veya stale"
        ;;
    esac
    ;;
  10|11)
    if [[ "$BYPASS_CHECK" == "warn" ]]; then
      note_warn "DNS kapsamı düşük — bazı cihazların Pi DNS kullanımı doğrulanamadı"
    else
      note_fail "DNS kapsamı düşük — bazı cihazların Pi DNS kullanımı doğrulanamadı"
      fail=1
    fi
    ;;
  12)
    if [[ "$BYPASS_CHECK" == "warn" ]]; then
      note_warn "DNS kapsami kesinlestirilemedi — modem envanteri veya cihaz gorunurlugu eksik"
    else
      note_fail "DNS kapsami kesinlestirilemedi — modem snapshot/cihaz kaydi UNKNOWN"
      fail=1
    fi
    ;;
  *)
    note_fail "audit script hatasi (exit $rc)"
    fail=1
    ;;
esac
exit "$fail"
