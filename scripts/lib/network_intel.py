#!/usr/bin/env python3
"""Shadow-mode Network Intelligence: unifies ZTE modem, NetAlertX, kernel ARP, and AdGuard aliases.

Stdlib-only, zero continuous RAM daemon. Persists canonical device state in SQLite,
detects persistent unknown devices (including privacy MACs without false single-scan noise),
distinguishes stale sources from offline devices, and exports sanitized summary + numeric metrics.
"""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timezone
import ipaddress
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tempfile
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from modem_inventory import load_modem_inventory  # noqa: E402

MAC_RE = re.compile(r"^(?:[0-9a-f]{2}:){5}[0-9a-f]{2}$", re.I)
NOISE_PREFIXES = ("01:", "33:", "ff:")
BAD_NAMES = frozenset({"", "?", "(name not found)", "(unknown)", "unknown", "unknown device", "unnamed", "n/a", "-"})

SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA busy_timeout = 3000;

CREATE TABLE IF NOT EXISTS devices (
    device_key TEXT PRIMARY KEY,
    mac TEXT NOT NULL DEFAULT '',
    ip TEXT NOT NULL DEFAULT '',
    display_name TEXT NOT NULL DEFAULT 'Tanımlanmadı',
    trust TEXT NOT NULL DEFAULT 'unknown',
    vendor TEXT NOT NULL DEFAULT '?',
    privacy_mac INTEGER NOT NULL DEFAULT 0,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    last_source TEXT NOT NULL DEFAULT '',
    seen_count INTEGER NOT NULL DEFAULT 1,
    online INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL DEFAULT 'offline',
    disconnects_24h INTEGER NOT NULL DEFAULT 0,
    last_alerted_at TEXT NOT NULL DEFAULT '',
    dns_verified INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    device_key TEXT NOT NULL,
    kind TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def _norm_mac(raw: Any) -> str:
    mac = str(raw or "").strip().lower().replace("-", ":")
    return mac if MAC_RE.fullmatch(mac) else ""


def _is_privacy_mac(mac: str) -> bool:
    if not mac or ":" not in mac:
        return False
    try:
        return bool(int(mac.split(":", 1)[0], 16) & 0x02)
    except ValueError:
        return False


def _is_noise_mac(mac: str) -> bool:
    return not mac or mac.startswith(NOISE_PREFIXES)


def _clean_name(raw: Any) -> str:
    name = re.sub(r"[\x00-\x1f\x7f]+", "", str(raw or "")).strip()
    if not name or name.lower() in BAD_NAMES or MAC_RE.fullmatch(name.replace("-", ":")):
        return ""
    if re.fullmatch(r"(?:\d{1,3}\.){3}\d{1,3}", name):
        return ""
    return name[:64]


def _load_aliases(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not path.is_file():
        return out
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            for k, v in raw.items():
                name = _clean_name(v)
                if k and name:
                    out[str(k).strip().lower()] = name
    except (OSError, json.JSONDecodeError):
        pass
    return out


def _in_lan_subnet(ip: str, lan_net: ipaddress.IPv4Network | None) -> bool:
    if not ip:
        return True
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if addr.is_loopback or addr.is_multicast or addr.is_link_local:
        return False
    if lan_net is not None:
        return addr in lan_net
    return True


def _collect_kernel_arp(
    gateway_ip: str = "",
    pi_ip: str = "",
    lan_net: ipaddress.IPv4Network | None = None,
) -> tuple[list[dict[str, Any]], bool]:
    try:
        proc = subprocess.run(
            ["ip", "-4", "-j", "neigh", "show"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            rows = json.loads(proc.stdout)
            out: list[dict[str, Any]] = []
            for row in rows:
                dev = str(row.get("dev") or "")
                if dev.startswith(("docker", "br-", "veth", "tailscale", "lo")):
                    continue
                ip = str(row.get("dst") or "").strip()
                mac = _norm_mac(row.get("lladdr"))
                states = [str(s).upper() for s in (row.get("state") or [])]
                if not ip or not mac or _is_noise_mac(mac):
                    continue
                if ip in {gateway_ip, pi_ip} or not _in_lan_subnet(ip, lan_net):
                    continue
                if any(s in {"FAILED", "INCOMPLETE"} for s in states):
                    continue
                if any(s in {"REACHABLE", "DELAY", "PROBE", "STALE", "PERMANENT"} for s in states):
                    out.append({
                        "mac": mac,
                        "ip": ip,
                        "name": "",
                        "vendor": "?",
                        "source": "kernel_arp",
                        "active": any(s in {"REACHABLE", "DELAY", "PROBE", "PERMANENT"} for s in states),
                    })
            return out, True
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
        pass
    return [], False


def _collect_netalert(db_path: Path, gateway_ip: str = "", pi_ip: str = "") -> tuple[list[dict[str, Any]], bool]:
    if not db_path.is_file():
        return [], False
    try:
        with closing(sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=1.5)) as con:
            cols = {r[1] for r in con.execute("PRAGMA table_info(Devices)")}
            present_col = "devPresentLastScan" if "devPresentLastScan" in cols else ("devPresent" if "devPresent" in cols else "0")
            rows = con.execute(
                f"SELECT devMac, devLastIP, devName, devVendor, COALESCE({present_col}, 0) "
                "FROM Devices WHERE COALESCE(devIsArchived, 0)=0"
            ).fetchall()
            out: list[dict[str, Any]] = []
            for mac_raw, ip_raw, name_raw, vendor_raw, present in rows:
                mac = _norm_mac(mac_raw)
                ip = str(ip_raw or "").strip()
                if not mac or _is_noise_mac(mac) or ip in {gateway_ip, pi_ip}:
                    continue
                if int(present or 0) != 1:
                    continue
                out.append({
                    "mac": mac,
                    "ip": ip,
                    "name": _clean_name(name_raw),
                    "vendor": _clean_name(vendor_raw) or "?",
                    "source": "netalertx",
                    "active": True,
                })
            return out, True
    except (sqlite3.Error, OSError):
        return [], False


def _load_dns_coverage_ips(coverage_path: Path) -> set[str]:
    if not coverage_path.is_file():
        return set()
    try:
        raw = json.loads(coverage_path.read_text(encoding="utf-8"))
        vals = raw.get("using_ips") or []
        return {str(v).strip() for v in vals if v}
    except (OSError, json.JSONDecodeError):
        return set()


def _atomic_write_json(path: Path, payload: dict[str, Any], mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _atomic_write_text(path: Path, text: str, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def sync(
    *,
    db_path: Path,
    summary_path: Path,
    prom_path: Path,
    modem_path: Path,
    netalert_db: Path,
    aliases_path: Path,
    coverage_path: Path,
    gateway_ip: str = "192.168.1.1",
    pi_ip: str = "",
    lan_subnet: str = "",
    min_seen_alert: int = 2,
    alert_cooldown_sec: int = 43200,
    collect_arp: bool = True,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    now_dt = datetime.now(timezone.utc)
    now_iso = now_dt.isoformat(timespec="seconds")
    now_ts = now_dt.timestamp()

    lan_net: ipaddress.IPv4Network | None = None
    if lan_subnet:
        try:
            net = ipaddress.ip_network(lan_subnet, strict=False)
            if isinstance(net, ipaddress.IPv4Network):
                lan_net = net
        except ValueError:
            lan_net = None

    aliases = _load_aliases(aliases_path)
    modem = load_modem_inventory(str(modem_path))
    modem_fresh = bool(modem.get("fresh"))
    nax_rows, nax_ok = _collect_netalert(netalert_db, gateway_ip, pi_ip)
    arp_rows, arp_ok = _collect_kernel_arp(gateway_ip, pi_ip, lan_net=lan_net) if collect_arp else ([], False)
    dns_ips = _load_dns_coverage_ips(coverage_path)

    merged: dict[str, dict[str, Any]] = {}

    def ingest(mac: str, ip: str, name: str, vendor: str, source: str, privacy: bool | None = None) -> None:
        if not mac or _is_noise_mac(mac):
            return
        if ip and (ip in {gateway_ip, pi_ip} or not _in_lan_subnet(ip, lan_net)):
            return
        rec = merged.setdefault(
            mac,
            {
                "mac": mac,
                "ip": "",
                "name": "",
                "vendor": "?",
                "sources": [],
                "privacy_mac": _is_privacy_mac(mac) if privacy is None else bool(privacy),
            },
        )
        if ip and not rec["ip"]:
            rec["ip"] = ip
        if name and not rec["name"]:
            rec["name"] = name
        if vendor and vendor != "?" and rec["vendor"] == "?":
            rec["vendor"] = vendor
        if source not in rec["sources"]:
            rec["sources"].append(source)

    if modem_fresh:
        for d in modem.get("devices") or []:
            mac = _norm_mac(d.get("mac"))
            ip = str(d.get("ip") or "").strip()
            name = _clean_name(d.get("name") or d.get("label"))
            ingest(mac, ip, name, "?", "zte_modem", privacy=d.get("privacy_mac"))

    for d in nax_rows:
        ingest(d["mac"], d["ip"], d["name"], d["vendor"], "netalertx")

    for d in arp_rows:
        if d.get("active", True) or d["mac"] in merged:
            ingest(d["mac"], d["ip"], d["name"], d["vendor"], "kernel_arp")

    source_fresh = modem_fresh or nax_ok or arp_ok
    db_path.parent.mkdir(parents=True, exist_ok=True)
    alerts_due: list[dict[str, Any]] = []

    with closing(sqlite3.connect(db_path, timeout=5.0)) as con:
        con.executescript(SCHEMA_SQL)
        existing = {
            row[0]: {
                "device_key": row[0],
                "mac": row[1],
                "ip": row[2],
                "display_name": row[3],
                "trust": row[4],
                "vendor": row[5],
                "privacy_mac": int(row[6]),
                "first_seen": row[7],
                "last_seen": row[8],
                "last_source": row[9],
                "seen_count": int(row[10]),
                "online": int(row[11]),
                "state": row[12],
                "disconnects_24h": int(row[13]),
                "last_alerted_at": row[14],
                "dns_verified": int(row[15]),
            }
            for row in con.execute(
                "SELECT device_key, mac, ip, display_name, trust, vendor, privacy_mac, "
                "first_seen, last_seen, last_source, seen_count, online, state, "
                "disconnects_24h, last_alerted_at, dns_verified FROM devices"
            )
        }

        if not source_fresh:
            con.execute("UPDATE devices SET state='stale_source' WHERE online=1")
        else:
            if lan_net is not None:
                non_lan = [k for k, v in existing.items() if v["ip"] and not _in_lan_subnet(v["ip"], lan_net)]
                for k in non_lan:
                    con.execute("DELETE FROM devices WHERE device_key=?", (k,))
                    existing.pop(k, None)
            seen_keys: set[str] = set()
            for mac, item in merged.items():
                key = mac
                seen_keys.add(key)
                ip = item["ip"]
                alias = aliases.get(mac) or (aliases.get(ip) if ip else "") or ""
                prev = existing.get(key)
                prev_name = prev["display_name"] if prev and _clean_name(prev["display_name"]) and prev["display_name"] != "Tanımlanmadı" else ""
                display_name = alias or item["name"] or prev_name or "Tanımlanmadı"
                trust = prev["trust"] if prev and prev["trust"] in {"trusted", "guest"} else ("trusted" if display_name != "Tanımlanmadı" else "unknown")
                seen_count = (prev["seen_count"] + 1) if prev else 1
                dns_ver = 1 if (ip and ip in dns_ips) else (prev["dns_verified"] if prev and not dns_ips else 0)
                src_str = ",".join(item["sources"])
                last_alerted = prev["last_alerted_at"] if prev else ""

                if prev is None:
                    con.execute(
                        "INSERT INTO devices (device_key, mac, ip, display_name, trust, vendor, privacy_mac, "
                        "first_seen, last_seen, last_source, seen_count, online, state, disconnects_24h, last_alerted_at, dns_verified) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 'online', 0, '', ?)",
                        (key, mac, ip, display_name, trust, item["vendor"], int(item["privacy_mac"]),
                         now_iso, now_iso, src_str, seen_count, dns_ver),
                    )
                    con.execute(
                        "INSERT INTO events (ts, device_key, kind, detail) VALUES (?, ?, 'seen_new', ?)",
                        (now_iso, key, src_str),
                    )
                else:
                    if prev["online"] == 0:
                        con.execute(
                            "INSERT INTO events (ts, device_key, kind, detail) VALUES (?, ?, 'connected', ?)",
                            (now_iso, key, src_str),
                        )
                    con.execute(
                        "UPDATE devices SET mac=?, ip=?, display_name=?, trust=?, vendor=?, privacy_mac=?, "
                        "last_seen=?, last_source=?, seen_count=?, online=1, state='online', dns_verified=? "
                        "WHERE device_key=?",
                        (mac, ip or prev["ip"], display_name, trust,
                         item["vendor"] if item["vendor"] != "?" else prev["vendor"],
                         int(item["privacy_mac"]), now_iso, src_str, seen_count, dns_ver, key),
                    )

                if trust == "unknown" and seen_count >= min_seen_alert:
                    can_alert = True
                    if last_alerted:
                        try:
                            prev_alert_ts = datetime.fromisoformat(last_alerted.replace("Z", "+00:00")).timestamp()
                            if now_ts - prev_alert_ts < alert_cooldown_sec:
                                can_alert = False
                        except ValueError:
                            pass
                    if can_alert:
                        alerts_due.append({
                            "device_key": key,
                            "mac": mac,
                            "ip": ip or "?",
                            "vendor": item["vendor"],
                            "privacy_mac": bool(item["privacy_mac"]),
                            "seen_count": seen_count,
                            "sources": item["sources"],
                        })
                        con.execute(
                            "UPDATE devices SET last_alerted_at=? WHERE device_key=?",
                            (now_iso, key),
                        )

            for key, prev in existing.items():
                if key not in seen_keys and prev["online"] == 1:
                    con.execute(
                        "UPDATE devices SET online=0, state='offline', disconnects_24h=disconnects_24h+1 WHERE device_key=?",
                        (key,),
                    )
                    con.execute(
                        "INSERT INTO events (ts, device_key, kind, detail) VALUES (?, ?, 'disconnected', ?)",
                        (now_iso, key, prev["last_source"]),
                    )

        rows_now = con.execute(
            "SELECT device_key, mac, ip, display_name, trust, privacy_mac, last_seen, last_source, state, seen_count "
            "FROM devices ORDER BY online DESC, last_seen DESC"
        ).fetchall()
        con.execute("INSERT OR REPLACE INTO meta VALUES ('last_sync', ?)", (now_iso,))
        con.commit()

    online_rows = [r for r in rows_now if r[8] == "online"]
    stale_rows = [r for r in rows_now if r[8] == "stale_source"]
    active_rows = online_rows if source_fresh else stale_rows
    unknown_online = [r for r in active_rows if r[4] == "unknown"]
    privacy_unknown_online = [r for r in unknown_online if int(r[5]) == 1]

    summary = {
        "ts": now_iso,
        "source_fresh": source_fresh,
        "sources": {
            "modem": modem_fresh,
            "netalertx": nax_ok,
            "kernel_arp": arp_ok,
        },
        "online_total": len(active_rows),
        "known_online": len(active_rows) - len(unknown_online),
        "unknown_online": len(unknown_online),
        "privacy_unknown_online": len(privacy_unknown_online),
        "known_devices_total": sum(1 for r in rows_now if r[4] == "trusted"),
        "alerts_emitted": len(alerts_due),
        "devices_preview": [
            {
                "name": r[3],
                "trust": r[4],
                "privacy_mac": bool(r[5]),
                "state": r[8],
                "source": r[7],
            }
            for r in active_rows[:12]
        ],
    }
    _atomic_write_json(summary_path, summary, mode=0o644)

    prom_text = (
        "# HELP pi_gateway_net_intel_devices_online Online devices tracked by unified Network Intelligence\n"
        "# TYPE pi_gateway_net_intel_devices_online gauge\n"
        f"pi_gateway_net_intel_devices_online {summary['online_total']}\n"
        "# HELP pi_gateway_net_intel_unknown_online Online unknown devices tracked by Network Intelligence\n"
        "# TYPE pi_gateway_net_intel_unknown_online gauge\n"
        f"pi_gateway_net_intel_unknown_online {summary['unknown_online']}\n"
        "# HELP pi_gateway_net_intel_privacy_unknown_online Online unknown devices using private/randomized MACs\n"
        "# TYPE pi_gateway_net_intel_privacy_unknown_online gauge\n"
        f"pi_gateway_net_intel_privacy_unknown_online {summary['privacy_unknown_online']}\n"
        "# HELP pi_gateway_net_intel_source_fresh 1 when at least one LAN discovery source was fresh\n"
        "# TYPE pi_gateway_net_intel_source_fresh gauge\n"
        f"pi_gateway_net_intel_source_fresh {int(source_fresh)}\n"
        "# HELP pi_gateway_net_intel_known_devices_total Total trusted/known devices in Network Intelligence\n"
        "# TYPE pi_gateway_net_intel_known_devices_total gauge\n"
        f"pi_gateway_net_intel_known_devices_total {summary['known_devices_total']}\n"
    )
    _atomic_write_text(prom_path, prom_text, mode=0o644)
    return summary, alerts_due


def format_report(summary_path: Path, db_path: Path) -> str:
    if not summary_path.is_file():
        return "Ağ Zekâsı henüz senkronize edilmedi."
    try:
        s = json.loads(summary_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return "Ağ Zekâsı özeti okunamadı."
    src = s.get("sources") or {}
    src_line = ", ".join(k for k, v in (("Modem", src.get("modem")), ("NetAlertX", src.get("netalertx")), ("ARP", src.get("kernel_arp"))) if v) or "veri yok"
    lines = [
        "<b>Ev Ağı Özeti (Network Intelligence)</b>",
        f"Çevrimiçi: <b>{s.get('online_total', 0)}</b> (Tanınan: {s.get('known_online', 0)}, Tanınmayan: {s.get('unknown_online', 0)})",
        f"Kaynaklar: <code>{src_line}</code> (taze={bool(s.get('source_fresh'))})",
    ]
    if db_path.is_file():
        try:
            with closing(sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0)) as con:
                rows = con.execute(
                    "SELECT display_name, ip, trust, privacy_mac, state, last_source "
                    "FROM devices WHERE state IN ('online','stale_source') "
                    "ORDER BY trust='unknown' DESC, display_name COLLATE NOCASE LIMIT 12"
                ).fetchall()
                for name, ip, trust, priv, state, lsrc in rows:
                    tag = "özel-MAC" if priv else trust
                    lines.append(f"• {name} ({ip or '?'}) [{tag} · {lsrc}]")
        except sqlite3.Error:
            pass
    return "\n".join(lines)


def _self_check() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        modem_path = root / "modem.json"
        modem_path.write_text(
            json.dumps({
                "schema_version": 1,
                "source": "zte-h3600p",
                "fetched_at": datetime.now(timezone.utc).isoformat(),
                "devices": [
                    {"mac": "aa:bb:cc:dd:ee:01", "ip": "192.0.2.10", "name": "MacBook", "privacy_mac": False},
                    {"mac": "02:aa:bb:cc:dd:02", "ip": "192.0.2.20", "privacy_mac": True},
                    {"mac": "02:42:ac:13:00:02", "ip": "172.19.0.2", "name": "(unknown)", "privacy_mac": True},
                ],
            }),
            encoding="utf-8",
        )
        db = root / "net.db"
        summary = root / "summary.json"
        prom = root / "net.prom"
        # Scan 1: unknown privacy MAC seen once -> tracked, no immediate spam alert; docker bridge 172.19.x filtered
        s1, a1 = sync(
            db_path=db, summary_path=summary, prom_path=prom,
            modem_path=modem_path, netalert_db=root / "missing.db",
            aliases_path=root / "aliases.json", coverage_path=root / "cov.json",
            lan_subnet="192.0.2.0/24",
            collect_arp=False,
        )
        assert s1["online_total"] == 2, s1
        assert s1["unknown_online"] == 1, s1
        assert s1["privacy_unknown_online"] == 1, s1
        assert len(a1) == 0, a1
        # Scan 2: persistent unknown privacy MAC -> emits 1 alert
        s2, a2 = sync(
            db_path=db, summary_path=summary, prom_path=prom,
            modem_path=modem_path, netalert_db=root / "missing.db",
            aliases_path=root / "aliases.json", coverage_path=root / "cov.json",
            lan_subnet="192.0.2.0/24",
            collect_arp=False,
        )
        assert len(a2) == 1 and a2[0]["privacy_mac"] is True, a2
        # Scan 3 (within cooldown): no repeat alert
        _, a3 = sync(
            db_path=db, summary_path=summary, prom_path=prom,
            modem_path=modem_path, netalert_db=root / "missing.db",
            aliases_path=root / "aliases.json", coverage_path=root / "cov.json",
            lan_subnet="192.0.2.0/24",
            collect_arp=False,
        )
        assert len(a3) == 0, a3
        # Stale modem source: devices become stale_source, not offline
        modem_path.write_text(
            json.dumps({
                "schema_version": 1,
                "source": "zte-h3600p",
                "fetched_at": "2020-01-01T00:00:00+00:00",
                "devices": [],
            }),
            encoding="utf-8",
        )
        s4, _ = sync(
            db_path=db, summary_path=summary, prom_path=prom,
            modem_path=modem_path, netalert_db=root / "missing.db",
            aliases_path=root / "aliases.json", coverage_path=root / "cov.json",
            lan_subnet="192.0.2.0/24",
            collect_arp=False,
        )
        assert s4["source_fresh"] is False and s4["online_total"] == 2, s4
        assert "pi_gateway_net_intel_unknown_online 1" in prom.read_text(encoding="utf-8")
    print("[network-intel] self-check OK")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Network Intelligence sync & reporting")
    ap.add_argument("action", nargs="?", default="sync", choices=("sync", "report"))
    ap.add_argument("--self-check", action="store_true")
    ap.add_argument("--notify", action="store_true")
    ap.add_argument("--remote-dir", default=os.environ.get("REMOTE_DIR", os.path.expanduser("~/pi-gateway")))
    ap.add_argument("--db", default="/var/lib/pi-gateway/network-intel.db")
    ap.add_argument("--summary", default="/var/lib/pi-gateway/network-intel-summary.json")
    ap.add_argument("--prom", default="/var/lib/pi-gateway/metrics/pi_gateway_net_intel.prom")
    args = ap.parse_args(argv)

    if args.self_check:
        _self_check()
        return 0
    if args.action == "report":
        print(format_report(Path(args.summary), Path(args.db)))
        return 0

    remote = Path(args.remote_dir)
    summary, alerts = sync(
        db_path=Path(args.db),
        summary_path=Path(args.summary),
        prom_path=Path(args.prom),
        modem_path=Path(os.environ.get("MODEM_INVENTORY_PATH", remote / "data/modem-inventory.json")),
        netalert_db=Path(os.environ.get("NETALERTX_DB", remote / "data/netalertx/db/app.db")),
        aliases_path=Path(os.environ.get("ADGUARD_CLIENT_ALIASES_PATH", "/var/lib/pi-gateway/client-aliases.json")),
        coverage_path=Path(os.environ.get("ADGUARD_DNS_COVERAGE_STATE_PATH", "/var/lib/pi-gateway/dns-coverage-state.json")),
        gateway_ip=os.environ.get("LAN_GATEWAY", "192.168.1.1"),
        pi_ip=os.environ.get("PI_STATIC_IP", ""),
        lan_subnet=os.environ.get("LAN_SUBNET_CIDR", ""),
        min_seen_alert=int(os.environ.get("NET_INTEL_MIN_SEEN", "2")),
        alert_cooldown_sec=int(os.environ.get("NET_INTEL_ALERT_COOLDOWN_SEC", "43200")),
    )
    if args.notify and alerts:
        print(json.dumps({"alerts": alerts, "summary": summary}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
