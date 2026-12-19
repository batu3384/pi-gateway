#!/usr/bin/env python3
"""Shadow-mode Network Intelligence: unifies ZTE modem, NetAlertX, kernel ARP, and AdGuard aliases.

Stdlib-only, zero continuous RAM daemon. Persists canonical device state in SQLite,
detects persistent unknown devices (including privacy MACs without false single-scan noise),
distinguishes stale sources from offline devices, and exports sanitized summary + numeric metrics.
"""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timedelta, timezone
import fcntl
import html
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

from gateway_observations import dns_coverage  # noqa: E402
from modem_inventory import dhcp_evidence, load_modem_inventory  # noqa: E402

MAC_RE = re.compile(r"^(?:[0-9a-f]{2}:){5}[0-9a-f]{2}$", re.I)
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
CREATE TABLE IF NOT EXISTS coverage_scans (
    scan_ts INTEGER PRIMARY KEY,
    modem_ts INTEGER NOT NULL UNIQUE,
    shared INTEGER NOT NULL,
    modem_only INTEGER NOT NULL,
    netalert_only INTEGER NOT NULL,
    arp_only INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS wan_traffic (
    ts INTEGER PRIMARY KEY,
    day TEXT NOT NULL,
    month TEXT NOT NULL,
    rx_total INTEGER NOT NULL,
    tx_total INTEGER NOT NULL,
    rx_delta INTEGER NOT NULL,
    tx_delta INTEGER NOT NULL,
    uptime_sec INTEGER NOT NULL DEFAULT -1,
    reset_detected INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS device_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    device_key TEXT NOT NULL,
    state TEXT NOT NULL,
    band TEXT NOT NULL DEFAULT '',
    rssi INTEGER,
    link_rate_mbps REAL,
    dns_verified INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS events_kind_ts ON events(kind, ts, device_key);
CREATE INDEX IF NOT EXISTS wan_traffic_day ON wan_traffic(day);
CREATE INDEX IF NOT EXISTS wan_traffic_month ON wan_traffic(month);
CREATE INDEX IF NOT EXISTS device_history_dev_ts ON device_history(device_key, ts);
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
    return not mac or mac == "00:00:00:00:00:00" or bool(int(mac[:2], 16) & 1)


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
                name = _clean_name(v) if isinstance(v, str) else ""
                if k and name:
                    out[_norm_mac(k) or str(k).strip().lower()] = name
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
    if addr.version != 4 or addr.is_loopback or addr.is_multicast or addr.is_link_local or addr.is_unspecified:
        return False
    if lan_net is not None:
        return addr in lan_net and addr not in {lan_net.network_address, lan_net.broadcast_address}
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
                        "active": any(s in {"REACHABLE", "DELAY", "PROBE"} for s in states),
                    })
            return out, True
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
        pass
    return [], False


def _collect_netalert(db_path: Path, gateway_ip: str, pi_ip: str, now: float) -> tuple[list[dict[str, Any]], str, bool]:
    if not db_path.is_file():
        return [], "", False
    try:
        with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1.5)) as con:
            # The pinned NetAlertX image stores scanDate in UTC; a writable WAL is not a scan.
            con.execute("BEGIN")
            scan = con.execute("SELECT scanDate FROM Online_History ORDER BY rowid DESC LIMIT 1").fetchone()
            if not scan or not scan[0]:
                return [], "", True
            stamp = datetime.fromisoformat(str(scan[0]).replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            if not 0 <= now - stamp.timestamp() <= 1800:
                return [], "", True
            cols = {r[1] for r in con.execute("PRAGMA table_info(Devices)")}
            present_col = "devPresentLastScan" if "devPresentLastScan" in cols else "devPresent"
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
            return out, stamp.isoformat(), True
    except (sqlite3.Error, OSError, ValueError, TypeError, OverflowError):
        return [], "", False


def _load_dns_clients(coverage_path: Path, now: float) -> set[tuple[str, str]]:
    clients = dns_coverage(coverage_path, now).get("verified_clients")
    if not isinstance(clients, dict):
        return set()
    return {(ip, _norm_mac(mac)) for ip, mac in clients.items() if _norm_mac(mac)}


def _atomic_write_json(path: Path, payload: dict[str, Any], mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        if os.geteuid() == 0:
            pstat = path.parent.stat()
            os.chown(tmp, pstat.st_uid, pstat.st_gid)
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
        if os.geteuid() == 0:
            pstat = path.parent.stat()
            os.chown(tmp, pstat.st_uid, pstat.st_gid)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def pending_alerts(con: sqlite3.Connection, now: datetime, min_seen: int, cooldown: int,
                   netalert_enabled: bool = True) -> list[dict[str, Any]]:
    cutoff = (now - timedelta(seconds=max(0, cooldown))).isoformat(timespec="seconds")
    fresh_since = (now - timedelta(minutes=12)).isoformat(timespec="seconds")
    rows = con.execute(
        "SELECT device_key, mac, ip, vendor, privacy_mac, seen_count, last_source FROM devices "
        "WHERE trust='unknown' AND state='online' AND seen_count>=? AND last_seen BETWEEN ? AND ? "
        "AND last_alerted_at<=? ORDER BY last_alerted_at, first_seen, device_key",
        (max(1, min_seen), fresh_since, now.isoformat(timespec="seconds"), cutoff),
    )
    return [
        {"device_key": key, "mac": mac, "ip": ip or "?", "vendor": vendor, "privacy_mac": bool(priv),
         "seen_count": seen, "sources": sources.split(",")}
        for key, mac, ip, vendor, priv, seen, sources in rows
        if priv or not netalert_enabled or "netalertx" not in sources.split(",")
    ]


def acknowledge(con: sqlite3.Connection, keys: list[str], now: datetime) -> None:
    if not keys or len(keys) > 5 or not all(isinstance(k, str) and MAC_RE.fullmatch(k) for k in keys):
        raise ValueError("Expected a bounded list of device keys")
    with con:
        con.executemany(
            "UPDATE devices SET last_alerted_at=? WHERE device_key=? AND trust='unknown'",
            [(now.isoformat(timespec="seconds"), k) for k in keys],
        )


def compare_scans(con: sqlite3.Connection, now: int, modem_stamp: str | None,
                  nax_stamp: str, modem: set[str], reference: set[str], arp: set[str]) -> dict[str, int | float]:
    # Only paired scans count. NetAlertX can itself populate the neighbor cache,
    # so keep a stricter modem-only comparison alongside the passive ARP result.
    if modem_stamp and nax_stamp:
        modem_ts = int(datetime.fromisoformat(modem_stamp.replace("Z", "+00:00")).timestamp())
        nax_ts = int(datetime.fromisoformat(nax_stamp).timestamp())
        if abs(modem_ts - nax_ts) <= 600 and max(modem_ts, nax_ts) <= now:
            con.execute(
                "INSERT INTO coverage_scans VALUES (?,?,?,?,?,?) ON CONFLICT DO NOTHING",
                (nax_ts, modem_ts, len(modem & reference), len(modem - reference),
                 len(reference - modem), len((reference - modem) & arp)),
            )
    scans, hours, shared, extra, missed, arp_only = con.execute(
        "SELECT count(*), count(DISTINCT scan_ts / 3600), sum(shared), sum(modem_only), "
        "sum(netalert_only), sum(arp_only) FROM coverage_scans WHERE scan_ts > ? AND scan_ts <= ?",
        (now - 7 * 86400, now),
    ).fetchone()
    total = (shared or 0) + (missed or 0)
    return {
        "scans": scans, "hours": hours, "reference_observations": total,
        "modem_only": extra or 0, "netalert_only": missed or 0,
        "missed_after_arp": (missed or 0) - (arp_only or 0),
        "modem_coverage_pct": round(100 * shared / total, 2) if total else -1,
    }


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
    modem_enabled: bool = True,
    netalert_enabled: bool = True,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    now_dt = datetime.now(timezone.utc)
    now_iso = now_dt.isoformat(timespec="seconds")
    now_ts = now_dt.timestamp()

    lan_net = ipaddress.IPv4Network(lan_subnet, strict=False) if lan_subnet else None

    aliases = _load_aliases(aliases_path)
    modem = load_modem_inventory(str(modem_path)) if modem_enabled else {}
    modem_fresh = bool(modem.get("fresh"))
    nax_rows, nax_scan, nax_readable = (_collect_netalert(netalert_db, gateway_ip, pi_ip, now_ts)
                                        if netalert_enabled else ([], "", None))
    nax_ok = bool(nax_scan)
    arp_rows, arp_ok = _collect_kernel_arp(gateway_ip, pi_ip, lan_net=lan_net) if collect_arp else ([], False)
    dns_clients = _load_dns_clients(coverage_path, now_ts)

    merged: dict[str, dict[str, Any]] = {}

    def ingest(
        mac: str,
        ip: str,
        name: str,
        vendor: str,
        source: str,
        privacy: bool | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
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
                "band": "",
                "rssi": None,
                "link_rate_mbps": None,
                "connection": "",
                "net_kind": "",
                "rx_bytes": None,
                "tx_bytes": None,
                "online_duration_sec": None,
            },
        )
        if ip and not rec["ip"]:
            rec["ip"] = ip
        if name and not rec["name"]:
            rec["name"] = name
        if vendor and vendor != "?" and rec["vendor"] == "?":
            rec["vendor"] = vendor
        if extra:
            for field in ("band", "rssi", "link_rate_mbps", "connection", "net_kind", "rx_bytes", "tx_bytes", "online_duration_sec"):
                val = extra.get(field)
                if val not in (None, "") and rec.get(field) in (None, ""):
                    rec[field] = val
        if source not in rec["sources"]:
            rec["sources"].append(source)

    if modem_fresh:
        for d in modem.get("devices") or []:
            mac = _norm_mac(d.get("mac"))
            ip = str(d.get("ip") or "").strip()
            name = _clean_name(d.get("name") or d.get("label"))
            band = str(d.get("band") or "").strip()
            port = str(d.get("port") or "").strip()
            net_kind = str(d.get("network") or "").strip().upper()
            if net_kind not in {"WLAN", "LAN"}:
                net_kind = "WLAN" if (band or type(d.get("rssi")) is int or port.upper().startswith("SSID")) else ("LAN" if port.upper().startswith("LAN") else "")
            conn = port or band or (net_kind if net_kind not in {"", "UNKNOWN"} else "")
            ingest(
                mac,
                ip,
                name,
                "?",
                "zte_modem",
                privacy=d.get("privacy_mac"),
                extra={
                    "band": band,
                    "rssi": d.get("rssi") if type(d.get("rssi")) is int else None,
                    "link_rate_mbps": float(d["link_rate_mbps"]) if d.get("link_rate_mbps") is not None else None,
                    "connection": conn,
                    "net_kind": net_kind,
                    "rx_bytes": int(d["rx_bytes"]) if d.get("rx_bytes") is not None else None,
                    "tx_bytes": int(d["tx_bytes"]) if d.get("tx_bytes") is not None else None,
                    "online_duration_sec": int(d["online_duration_sec"]) if d.get("online_duration_sec") is not None else None,
                },
            )

    for d in nax_rows:
        ingest(d["mac"], d["ip"], d["name"], d["vendor"], "netalertx")

    for d in arp_rows:
        if d.get("active", True):
            ingest(d["mac"], d["ip"], d["name"], d["vendor"], "kernel_arp")

    collection = modem.get("collection") if isinstance(modem.get("collection"), dict) else {}
    wifi_complete = bool((collection.get("wifi") or {}).get("complete", True)) if modem_fresh else False
    lan_complete = bool((collection.get("lan") or {}).get("complete", True)) if modem_fresh else False
    modem_clients_complete = modem_fresh and wifi_complete and lan_complete

    modem_macs = {mac for mac, row in merged.items() if "zte_modem" in row["sources"]}
    arp_macs = {mac for mac, row in merged.items() if "kernel_arp" in row["sources"]}
    reference_macs = {mac for mac, row in merged.items() if "netalertx" in row["sources"]}
    native_macs = modem_macs | arp_macs
    source_fresh = modem_fresh or nax_ok or bool(arp_macs)
    db_path.parent.mkdir(parents=True, exist_ok=True)

    if not db_path.exists():
        db_path.touch(mode=0o600)
    with closing(sqlite3.connect(db_path, timeout=5.0)) as con:
        con.executescript(SCHEMA_SQL)
        cols = {row[1] for row in con.execute("PRAGMA table_info(devices)")}
        for col, col_def in (
            ("band", "TEXT NOT NULL DEFAULT ''"),
            ("rssi", "INTEGER"),
            ("link_rate_mbps", "REAL"),
            ("connection", "TEXT NOT NULL DEFAULT ''"),
            ("net_kind", "TEXT NOT NULL DEFAULT ''"),
            ("rx_bytes", "INTEGER"),
            ("tx_bytes", "INTEGER"),
            ("online_duration_sec", "INTEGER"),
            ("last_dns_verified_at", "TEXT NOT NULL DEFAULT ''"),
        ):
            if col not in cols:
                con.execute(f"ALTER TABLE devices ADD COLUMN {col} {col_def}")
        con.execute("BEGIN IMMEDIATE")
        samples = {"zte_modem": modem.get("fetched_at") if modem_fresh else None, "netalertx": nax_scan}
        comparison = {}
        if netalert_enabled and modem_enabled:
            comparison = compare_scans(con, int(now_ts), samples["zte_modem"], nax_scan,
                                       modem_macs, reference_macs, arp_macs)
        prior_samples = dict(con.execute("SELECT key, value FROM meta"))
        new_sources = {k for k, v in samples.items() if v and v != prior_samples.get(k)}
        con.executemany("INSERT OR REPLACE INTO meta VALUES (?, ?)", [(k, v) for k, v in samples.items() if v])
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
                "band": row[16] or "",
                "rssi": row[17],
                "net_kind": row[18] or "",
                "last_dns_verified_at": row[19] or "",
            }
            for row in con.execute(
                "SELECT device_key, mac, ip, display_name, trust, vendor, privacy_mac, "
                "first_seen, last_seen, last_source, seen_count, online, state, "
                "disconnects_24h, last_alerted_at, dns_verified, band, rssi, net_kind, last_dns_verified_at "
                "FROM devices"
            )
        }

        def _record_history(dev_key: str, state: str, band: str, rssi: int | None, rate: float | None, dns_v: int) -> None:
            last_row = con.execute(
                "SELECT ts, state, band, rssi, dns_verified FROM device_history WHERE device_key=? ORDER BY id DESC LIMIT 1",
                (dev_key,),
            ).fetchone()
            rssi_bucket = (rssi // 5) if isinstance(rssi, int) else None
            should_write = last_row is None
            if last_row is not None:
                prev_ts, prev_st, prev_band, prev_rssi, prev_dns = last_row
                prev_bucket = (prev_rssi // 5) if isinstance(prev_rssi, int) else None
                try:
                    age_sec = now_ts - datetime.fromisoformat(prev_ts).timestamp()
                except ValueError:
                    age_sec = 9999
                if (prev_st, prev_band, prev_bucket, prev_dns) != (state, band, rssi_bucket, dns_v) or age_sec >= 3600:
                    should_write = True
            if should_write:
                con.execute(
                    "INSERT INTO device_history (ts, device_key, state, band, rssi, link_rate_mbps, dns_verified) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (now_iso, dev_key, state, band, rssi, rate, dns_v),
                )

        if not source_fresh:
            con.execute("UPDATE devices SET state='stale_source', dns_verified=0 WHERE online=1")
        else:
            if lan_net is not None:
                non_lan = [k for k, v in existing.items() if v["ip"] and not _in_lan_subnet(v["ip"], lan_net)]
                for k in non_lan:
                    con.execute("UPDATE devices SET online=0, state='out_of_scope', dns_verified=0 WHERE device_key=?", (k,))
                    existing.pop(k, None)
            seen_keys: set[str] = set()
            for mac, item in merged.items():
                key = mac
                seen_keys.add(key)
                ip = item["ip"]
                alias = aliases.get(mac) or ""
                prev = existing.get(key)
                prev_name = prev["display_name"] if prev and _clean_name(prev["display_name"]) and prev["display_name"] != "Tanımlanmadı" else ""
                display_name = alias or item["name"] or prev_name or "Tanımlanmadı"
                # Hostnames and DHCP addresses are labels, not operator approval.
                trust = "trusted" if mac in aliases else ("guest" if prev and prev["trust"] == "guest" else "unknown")
                observed = bool(new_sources.intersection(item["sources"])) or (
                    "kernel_arp" in item["sources"] and (not prev or prev["last_seen"] != now_iso)
                )
                last_seen = now_iso if observed or not prev else prev["last_seen"]
                seen_count = prev["seen_count"] + int(observed) if prev and prev["online"] else 1
                dns_ver = int((ip, mac) in dns_clients)
                last_dns_at = now_iso if dns_ver else (prev["last_dns_verified_at"] if prev else "")
                net_kind = item["net_kind"] or (prev["net_kind"] if prev else "")
                src_str = ",".join(item["sources"])

                if prev is None:
                    con.execute(
                        "INSERT INTO devices (device_key, mac, ip, display_name, trust, vendor, privacy_mac, "
                        "first_seen, last_seen, last_source, seen_count, online, state, disconnects_24h, "
                        "last_alerted_at, dns_verified, band, rssi, link_rate_mbps, connection, net_kind, "
                        "rx_bytes, tx_bytes, online_duration_sec, last_dns_verified_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 'online', 0, '', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (key, mac, ip, display_name, trust, item["vendor"], int(item["privacy_mac"]),
                         now_iso, now_iso, src_str, seen_count, dns_ver,
                         item["band"], item["rssi"], item["link_rate_mbps"], item["connection"], net_kind,
                         item["rx_bytes"], item["tx_bytes"], item["online_duration_sec"], last_dns_at),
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
                    elif item["band"] and prev["band"] and item["band"] != prev["band"]:
                        con.execute(
                            "INSERT INTO events (ts, device_key, kind, detail) VALUES (?, ?, 'band_change', ?)",
                            (now_iso, key, f"{prev['band']}->{item['band']}"),
                        )
                    con.execute(
                        "UPDATE devices SET mac=?, ip=?, display_name=?, trust=?, vendor=?, privacy_mac=?, "
                        "last_seen=?, last_source=?, seen_count=?, online=1, state='online', dns_verified=?, "
                        "band=?, rssi=?, link_rate_mbps=?, connection=?, net_kind=?, rx_bytes=?, tx_bytes=?, "
                        "online_duration_sec=?, last_dns_verified_at=? "
                        "WHERE device_key=?",
                        (mac, ip or prev["ip"], display_name, trust,
                         item["vendor"] if item["vendor"] != "?" else prev["vendor"],
                         int(item["privacy_mac"]), last_seen, src_str, seen_count, dns_ver,
                         item["band"], item["rssi"], item["link_rate_mbps"], item["connection"], net_kind,
                         item["rx_bytes"], item["tx_bytes"], item["online_duration_sec"], last_dns_at, key),
                    )
                _record_history(key, "online", item["band"], item["rssi"], item["link_rate_mbps"], dns_ver)

            for key, prev in existing.items():
                if key not in seen_keys and prev["online"] == 1:
                    sources = prev["last_source"].split(",")
                    # Guard against partial modem collection: an incomplete Wi-Fi/LAN pass must never forge disconnects.
                    prev_kind = prev.get("net_kind") or ""
                    modem_section_incomplete = (
                        "zte_modem" in sources
                        and modem_fresh
                        and (
                            (prev_kind == "WLAN" and not wifi_complete)
                            or (prev_kind == "LAN" and not lan_complete)
                            or (prev_kind == "" and not modem_clients_complete)
                        )
                    )
                    if modem_section_incomplete:
                        con.execute("UPDATE devices SET state='stale_source', dns_verified=0 WHERE device_key=?", (key,))
                        continue
                    if not any(source in new_sources for source in sources) and not (
                        sources == ["kernel_arp"] and arp_ok and (modem_clients_complete or nax_ok)
                    ):
                        con.execute("UPDATE devices SET state='stale_source', dns_verified=0 WHERE device_key=?", (key,))
                        continue
                    con.execute(
                        "UPDATE devices SET online=0, state='offline', dns_verified=0 WHERE device_key=?",
                        (key,),
                    )
                    con.execute(
                        "INSERT INTO events (ts, device_key, kind, detail) VALUES (?, ?, 'disconnected', ?)",
                        (now_iso, key, prev["last_source"]),
                    )
                    _record_history(key, "offline", prev.get("band", ""), None, None, 0)

        # WAN daily/monthly traffic accounting with counter-reset & modem-reboot protection
        modem_wan_raw = modem.get("wan") or {}
        if modem_fresh and "zte_modem" in new_sources and modem_wan_raw:
            try:
                cur_rx = int(modem_wan_raw.get("eth_rx_bytes"))
                cur_tx = int(modem_wan_raw.get("eth_tx_bytes"))
            except (TypeError, ValueError):
                cur_rx, cur_tx = -1, -1
            if cur_rx >= 0 and cur_tx >= 0:
                wan_up_sec = int(modem_wan_raw.get("uptime_sec") or -1)
                prev_wan = con.execute(
                    "SELECT rx_total, tx_total, uptime_sec FROM wan_traffic ORDER BY ts DESC LIMIT 1"
                ).fetchone()
                reset_det = 0
                if prev_wan is None:
                    rx_d, tx_d = 0, 0
                else:
                    p_rx, p_tx, p_up = int(prev_wan[0]), int(prev_wan[1]), int(prev_wan[2])
                    if cur_rx < p_rx or cur_tx < p_tx or (wan_up_sec >= 0 and p_up >= 0 and wan_up_sec < p_up):
                        reset_det = 1
                        rx_d = cur_rx if (wan_up_sec >= 0 and p_up >= 0 and wan_up_sec < p_up and cur_rx < p_rx) else 0
                        tx_d = cur_tx if (wan_up_sec >= 0 and p_up >= 0 and wan_up_sec < p_up and cur_tx < p_tx) else 0
                    else:
                        rx_d = cur_rx - p_rx
                        tx_d = cur_tx - p_tx
                day_str = now_dt.strftime("%Y-%m-%d")
                month_str = now_dt.strftime("%Y-%m")
                con.execute(
                    "INSERT OR REPLACE INTO wan_traffic (ts, day, month, rx_total, tx_total, rx_delta, tx_delta, uptime_sec, reset_detected) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (int(now_ts), day_str, month_str, cur_rx, cur_tx, rx_d, tx_d, wan_up_sec, reset_det),
                )
        # Prune bounded history tables (30d device_history, 45d wan_traffic, 30d events)
        con.execute("DELETE FROM device_history WHERE ts < ?", ((now_dt - timedelta(days=30)).isoformat(timespec="seconds"),))
        con.execute("DELETE FROM wan_traffic WHERE ts < ?", (int(now_ts) - 45 * 86400,))
        con.execute("DELETE FROM events WHERE ts < ?", ((now_dt - timedelta(days=30)).isoformat(timespec="seconds"),))

        day_key = now_dt.strftime("%Y-%m-%d")
        month_key = now_dt.strftime("%Y-%m")
        today_rx, today_tx = con.execute(
            "SELECT COALESCE(SUM(rx_delta), 0), COALESCE(SUM(tx_delta), 0) FROM wan_traffic WHERE day=?", (day_key,)
        ).fetchone()
        month_rx, month_tx, resets_30d = con.execute(
            "SELECT COALESCE(SUM(rx_delta), 0), COALESCE(SUM(tx_delta), 0), COALESCE(SUM(reset_detected), 0) "
            "FROM wan_traffic WHERE month=?", (month_key,)
        ).fetchone()
        wan_samples_count = int(con.execute("SELECT count(*) FROM wan_traffic").fetchone()[0])

        con.execute(
            "WITH recent AS (SELECT device_key, count(*) AS n FROM events WHERE kind='disconnected' "
            "AND ts BETWEEN ? AND ? GROUP BY device_key) "
            "UPDATE devices SET disconnects_24h=COALESCE((SELECT n FROM recent WHERE recent.device_key=devices.device_key),0) "
            "WHERE disconnects_24h>0 OR device_key IN (SELECT device_key FROM recent)",
            ((now_dt - timedelta(days=1)).isoformat(timespec="seconds"), now_iso),
        )
        rows_now = con.execute(
            "SELECT device_key, mac, ip, display_name, trust, privacy_mac, last_seen, last_source, state, seen_count, "
            "dns_verified, last_dns_verified_at "
            "FROM devices ORDER BY online DESC, last_seen DESC"
        ).fetchall()
        con.execute("INSERT OR REPLACE INTO meta VALUES ('last_sync', ?)", (now_iso,))
        alerts_due = pending_alerts(con, now_dt, min_seen_alert, alert_cooldown_sec, netalert_enabled)
        con.commit()

    online_rows = [r for r in rows_now if r[8] == "online"]
    stale_rows = [r for r in rows_now if r[8] == "stale_source"]
    active_rows = online_rows
    unknown_online = [r for r in active_rows if r[4] == "unknown"]
    privacy_unknown_online = [r for r in unknown_online if int(r[5]) == 1]
    cutoff_24h = (now_dt - timedelta(hours=24)).isoformat(timespec="seconds")
    dns_verified_15m = sum(1 for r in active_rows if int(r[10]) == 1)
    dns_verified_24h = sum(1 for r in active_rows if int(r[10]) == 1 or (r[11] and r[11] >= cutoff_24h))
    modem_devices = [d for d in modem.get("devices", []) if _norm_mac(d.get("mac")) in modem_macs]

    modem_sys = modem.get("system") or {}
    modem_wan = modem.get("wan") or {}
    modem_sec = modem.get("security") or {}
    wifi_devs = [d for d in modem_devices if str(d.get("network") or "").upper() == "WLAN" or d.get("band") or type(d.get("rssi")) is int]
    lan_devs = [d for d in modem_devices if d not in wifi_devs]
    rssi_vals = [d["rssi"] for d in wifi_devs if type(d.get("rssi")) is int and -127 <= d["rssi"] < 0]
    modem_telemetry = {}
    if modem_fresh:
        wan_status = str(modem_wan.get("conn_status") or modem_wan.get("eth_status") or "").lower()
        modem_telemetry = {
            "cpu_pct": int(modem_sys["cpu_pct"]) if type(modem_sys.get("cpu_pct")) is int and modem_sys["cpu_pct"] >= 0 else -1,
            "mem_pct": int(modem_sys["mem_pct"]) if type(modem_sys.get("mem_pct")) is int and modem_sys["mem_pct"] >= 0 else -1,
            "uptime_sec": int(modem_sys["uptime_sec"]) if type(modem_sys.get("uptime_sec")) is int and modem_sys["uptime_sec"] >= 0 else -1,
            "wan_up": int(wan_status in {"connected", "up"}) if wan_status else -1,
            "wan_rx_bytes": int(modem_wan.get("eth_rx_bytes") or 0) if modem_wan else -1,
            "wan_tx_bytes": int(modem_wan.get("eth_tx_bytes") or 0) if modem_wan else -1,
            "wifi_clients": len(wifi_devs),
            "lan_clients": len(lan_devs),
            "wifi_rssi_min_dbm": min(rssi_vals) if rssi_vals else 0,
            "upnp_mappings": int(modem_sec["upnp_mappings"]) if type(modem_sec.get("upnp_mappings")) is int else -1,
        }

    wan_traffic = {
        "samples": wan_samples_count,
        "today_rx_bytes": int(today_rx),
        "today_tx_bytes": int(today_tx),
        "month_rx_bytes": int(month_rx),
        "month_tx_bytes": int(month_tx),
        "resets_month": int(resets_30d),
    } if wan_samples_count > 0 else {}

    summary = {
        "ts": now_iso,
        "source_fresh": source_fresh,
        "sources": {
            "modem": modem_fresh,
            "modem_complete": modem_clients_complete,
            "modem_wifi_complete": wifi_complete,
            "modem_lan_complete": lan_complete,
            "netalertx": nax_ok,
            "kernel_arp": arp_ok,
        },
        "online_total": len(active_rows),
        "native_online": len(native_macs) if modem_fresh or native_macs else -1,
        "netalert_only_now": len(reference_macs - native_macs) if nax_ok and modem_fresh else -1,
        "comparison_7d": comparison,
        "netalert_enabled": netalert_enabled,
        "netalert_db_readable": nax_readable,
        "modem_enabled": modem_enabled,
        "modem_telemetry": modem_telemetry,
        "wan_traffic": wan_traffic,
        "dns_verified_15m": dns_verified_15m,
        "dns_verified_24h": dns_verified_24h,
        "modem_evidence": {
            "clients": len(modem_macs),
            "named": len({_norm_mac(d["mac"]) for d in modem_devices if _clean_name(d.get("name"))}),
            "rssi": len({_norm_mac(d["mac"]) for d in modem_devices
                         if type(d.get("rssi")) is int and -127 <= d["rssi"] < 0}),
            "band": len({_norm_mac(d["mac"]) for d in modem_devices
                         if str(d.get("band") or "").lower() not in {"", "unknown", "?"}}),
            **dhcp_evidence(modem, pi_ip),
        } if modem_fresh else {},
        "stale_total": len(stale_rows),
        "known_online": len(active_rows) - len(unknown_online),
        "unknown_online": len(unknown_online),
        "privacy_unknown_online": len(privacy_unknown_online),
        "known_devices_total": sum(1 for r in rows_now if r[4] == "trusted" and r[8] != "out_of_scope"),
        "alerts_due": len(alerts_due),
        "devices_preview": [
            {
                "name": r[3],
                "trust": r[4],
                "privacy_mac": bool(r[5]),
                "state": r[8],
                "source": r[7],
                "confidence": "high" if "," in r[7] else ("low" if r[7] == "kernel_arp" else "medium"),
            }
            for r in active_rows[:12]
        ],
    }
    _atomic_write_json(summary_path, summary, mode=0o600)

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
        "# HELP pi_gateway_net_intel_collection_complete 1 when all active modem client sections (Wi-Fi + LAN) completed\n"
        "# TYPE pi_gateway_net_intel_collection_complete gauge\n"
        f"pi_gateway_net_intel_collection_complete {int(modem_clients_complete)}\n"
        "# HELP pi_gateway_net_intel_dns_verified_24h Online devices with Pi DNS evidence in last 24h\n"
        "# TYPE pi_gateway_net_intel_dns_verified_24h gauge\n"
        f"pi_gateway_net_intel_dns_verified_24h {dns_verified_24h}\n"
        "# HELP pi_gateway_net_intel_known_devices_total Total trusted/known devices in Network Intelligence\n"
        "# TYPE pi_gateway_net_intel_known_devices_total gauge\n"
        f"pi_gateway_net_intel_known_devices_total {summary['known_devices_total']}\n"
    )
    if wan_traffic:
        for src_k, prom_k in (
            ("today_rx_bytes", "pi_gateway_modem_wan_rx_today_bytes"),
            ("today_tx_bytes", "pi_gateway_modem_wan_tx_today_bytes"),
            ("month_rx_bytes", "pi_gateway_modem_wan_rx_month_bytes"),
            ("month_tx_bytes", "pi_gateway_modem_wan_tx_month_bytes"),
        ):
            prom_text += f"# TYPE {prom_k} gauge\n{prom_k} {wan_traffic[src_k]}\n"
    for field in ("native_online", "netalert_only_now"):
        prom_text += f"# TYPE pi_gateway_net_intel_{field} gauge\npi_gateway_net_intel_{field} {summary[field]}\n"
    for field, value in comparison.items():
        key = f"pi_gateway_net_intel_{field}_7d"
        prom_text += f"# TYPE {key} gauge\n{key} {value}\n"
    if modem_telemetry:
        for src_key, prom_key in (
            ("cpu_pct", "pi_gateway_modem_cpu_percent"),
            ("mem_pct", "pi_gateway_modem_memory_percent"),
            ("uptime_sec", "pi_gateway_modem_uptime_seconds"),
            ("wan_up", "pi_gateway_modem_wan_up"),
            ("wan_rx_bytes", "pi_gateway_modem_wan_rx_bytes"),
            ("wan_tx_bytes", "pi_gateway_modem_wan_tx_bytes"),
            ("wifi_clients", "pi_gateway_modem_wifi_clients"),
            ("lan_clients", "pi_gateway_modem_lan_clients"),
            ("wifi_rssi_min_dbm", "pi_gateway_modem_wifi_rssi_min_dbm"),
            ("upnp_mappings", "pi_gateway_modem_upnp_mappings"),
        ):
            val = modem_telemetry.get(src_key, -1)
            if src_key == "wifi_rssi_min_dbm":
                if val < 0:
                    prom_text += f"# TYPE {prom_key} gauge\n{prom_key} {val}\n"
            elif val >= 0:
                prom_text += f"# TYPE {prom_key} gauge\n{prom_key} {val}\n"
    _atomic_write_text(prom_path, prom_text, mode=0o644)
    return summary, alerts_due


def _fmt_bytes(num: int) -> str:
    if num < 0:
        return "?"
    val: float = float(num)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if val < 1024 or unit == "TiB":
            return f"{val:.1f} {unit}" if unit != "B" else f"{int(val)} B"
        val /= 1024
    return "?"


def format_report(summary_path: Path, db_path: Path) -> str:
    if not summary_path.is_file():
        return "Ağ Zekâsı henüz senkronize edilmedi."
    try:
        s = json.loads(summary_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return "Ağ Zekâsı özeti okunamadı."
    if not isinstance(s, dict) or s.get("source_fresh") is not True or not isinstance(s.get("sources"), dict):
        return "Ağ Zekâsı: güncel gözlem yok, çevrimiçi cihaz sayısı bilinmiyor."
    try:
        age = datetime.now(timezone.utc).timestamp() - datetime.fromisoformat(s["ts"]).timestamp()
        if not 0 <= age <= 720:
            return "Ağ Zekâsı: son ölçüm güncel değil."
    except (KeyError, ValueError, TypeError, OverflowError):
        return "Ağ Zekâsı: ölçüm zamanı okunamadı."
    src = s.get("sources") or {}
    src_line = ", ".join(k for k, v in (("Modem", src.get("modem")), ("NetAlertX", src.get("netalertx")), ("ARP", src.get("kernel_arp"))) if v) or "veri yok"
    lines = [
        "<b>Ev Ağı Özeti (Network Intelligence)</b>",
        f"Çevrimiçi: <b>{s.get('online_total', 0)}</b> (Tanınan: {s.get('known_online', 0)}, Etiketsiz: {s.get('unknown_online', 0)}, Belirsiz/Stale: {s.get('stale_total', 0)})",
        f"Kaynaklar: <code>{src_line}</code> (taze={bool(s.get('source_fresh'))}, tam={bool(src.get('modem_complete', True))})",
    ]
    if src.get("modem") and src.get("modem_complete") is False:
        missing_sec = [k for k, ok in (("Wi-Fi", src.get("modem_wifi_complete")), ("LAN", src.get("modem_lan_complete"))) if ok is False]
        lines.append(f"⚠️ Kısmi modem gözlemi ({', '.join(missing_sec) or 'eksik'}): görünmeyen cihazlar çevrimdışı sayılmadı.")
    if "dns_verified_24h" in s:
        lines.append(f"DNS doğrulama: son 15dk {s.get('dns_verified_15m', 0)}/{s.get('online_total', 0)} · son 24s {s.get('dns_verified_24h', 0)}/{s.get('online_total', 0)}")
    wt = s.get("wan_traffic") or {}
    if wt:
        lines.append(
            f"WAN Trafiği: Bugün ↓{_fmt_bytes(wt.get('today_rx_bytes', 0))} / ↑{_fmt_bytes(wt.get('today_tx_bytes', 0))} · "
            f"Bu ay ↓{_fmt_bytes(wt.get('month_rx_bytes', 0))} / ↑{_fmt_bytes(wt.get('month_tx_bytes', 0))}"
        )
    evidence = s.get("modem_evidence")
    if evidence:
        lines.append(f"Modem: {evidence['clients']} istemci · ad {evidence['named']} · "
                     f"sinyal verisi {evidence['rssi']} · bant verisi {evidence['band']}")
        if evidence.get("reservations", -1) >= 0:
            lines.append(f"DHCP rezervasyonu: {evidence['reservations']}")
        if evidence.get("dns1_is_pi", -1) >= 0:
            primary = "Pi" if evidence["dns1_is_pi"] else "Pi değil"
            secondary = {1: "tanımlı", 0: "boş", -1: "bilinmiyor"}[evidence["secondary_dns"]]
            lines.append(f"Modem ayarı: birincil DNS {primary} · ikincil DNS {secondary}.")
    elif s.get("modem_enabled"):
        lines.append("Modem envanteri güncel değil; istemci listesi eksik olabilir.")
    if s.get("netalert_only_now", -1) >= 0:
        lines.append(f"Modem + ARP: {s['native_online']} · yalnız NetAlertX: {s['netalert_only_now']}")
    elif s.get("netalert_enabled") and not src.get("netalertx"):
        lines.append("NetAlertX taraması güncel değil veya okunamadı.")
    comparison = s.get("comparison_7d")
    if comparison:
        lines.append(f"Son 7 gün: {comparison['scans']} eşleşen tarama, {comparison['hours']} farklı saat.")
        if comparison["reference_observations"]:
            lines.append(f"NetAlertX gözlemi: {comparison['reference_observations']} · "
                         f"modemde yok: {comparison['netalert_only']} · ARP dahil de yok: {comparison['missed_after_arp']} · "
                         f"yalnız modemde: {comparison['modem_only']}. Bunlar tekil cihaz sayısı değil.")
    if db_path.is_file():
        try:
            with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2.0)) as con:
                cols = {row[1] for row in con.execute("PRAGMA table_info(devices)")}
                has_rf = {"band", "rssi", "link_rate_mbps", "connection"}.issubset(cols)
                if has_rf:
                    rows = con.execute(
                        "SELECT display_name, ip, trust, privacy_mac, last_source, dns_verified, "
                        "disconnects_24h, band, rssi, link_rate_mbps, connection "
                        "FROM devices WHERE state='online' "
                        "ORDER BY trust='unknown' DESC, display_name COLLATE NOCASE LIMIT 12"
                    ).fetchall()
                else:
                    rows = [
                        (*r, "", None, None, "")
                        for r in con.execute(
                            "SELECT display_name, ip, trust, privacy_mac, last_source, dns_verified, disconnects_24h "
                            "FROM devices WHERE state='online' "
                            "ORDER BY trust='unknown' DESC, display_name COLLATE NOCASE LIMIT 12"
                        ).fetchall()
                    ]
                for name, ip, trust, priv, lsrc, dns, disconnects, band, rssi, rate, conn in rows:
                    tag = trust + (" · özel-MAC" if priv else "")
                    label = _clean_name(name) if trust == "trusted" else "Etiketsiz cihaz"
                    dns_label = "doğrulandı" if dns else "kanıt yok"
                    rf_parts = []
                    if band:
                        rf_parts.append(band)
                    elif conn:
                        rf_parts.append(conn)
                    if type(rssi) is int:
                        rf_parts.append(f"{rssi} dBm")
                    if rate:
                        rf_parts.append(f"{int(round(float(rate)))} Mbps")
                    rf_txt = (" · " + " ".join(rf_parts)) if rf_parts else ""
                    lines.append("• " + html.escape(f"{label} ({ip or '?'}) [{tag} · {lsrc}{rf_txt}] "
                                                   f"DNS: {dns_label} · 24 saatte kopma: {disconnects}"))
        except sqlite3.Error:
            lines.append("Cihaz ayrıntıları okunamadı.")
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
        (root / "aliases.json").write_text(json.dumps({"aa:bb:cc:dd:ee:01": "MacBook"}))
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
        snapshot = json.loads(modem_path.read_text())
        snapshot["fetched_at"] = datetime.now(timezone.utc).isoformat()
        modem_path.write_text(json.dumps(snapshot))
        s2, a2 = sync(
            db_path=db, summary_path=summary, prom_path=prom,
            modem_path=modem_path, netalert_db=root / "missing.db",
            aliases_path=root / "aliases.json", coverage_path=root / "cov.json",
            lan_subnet="192.0.2.0/24",
            collect_arp=False,
        )
        assert len(a2) == 1 and a2[0]["privacy_mac"] is True, a2
        with closing(sqlite3.connect(db)) as con:
            acknowledge(con, [a2[0]["device_key"]], datetime.now(timezone.utc))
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
        assert not s4["source_fresh"] and s4["online_total"] == 0 and s4["stale_total"] == 2, s4
        assert "pi_gateway_net_intel_source_fresh 0" in prom.read_text(encoding="utf-8")
    print("[network-intel] self-check OK")


def set_alias(aliases_path: Path, mac: str, name: str | None) -> dict[str, str]:
    """Add/update or remove a trusted MAC alias atomically with file locking and corruption protection."""
    norm_mac = _norm_mac(mac)
    if not norm_mac:
        raise ValueError("Geçerli bir MAC adresi gerekli (ör. aa:bb:cc:dd:ee:ff)")
    aliases_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = aliases_path.parent / f".{aliases_path.name}.lock"
    with open(lock_path, "a+", encoding="utf-8") as lock_fh:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
        try:
            current: dict[str, str] = {}
            file_mode = 0o644
            if aliases_path.exists():
                try:
                    file_mode = aliases_path.stat().st_mode & 0o777
                    raw = json.loads(aliases_path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError) as exc:
                    raise ValueError(f"Mevcut etiket dosyası okunamadı/bozuk; üzerine yazılmadı: {exc}") from exc
                if not isinstance(raw, dict):
                    raise ValueError("Mevcut etiket dosyası JSON nesnesi değil; üzerine yazılmadı")
                for k, v in raw.items():
                    if not isinstance(k, str) or not isinstance(v, str):
                        continue
                    key_clean = _norm_mac(k) or k.strip().lower()
                    val_clean = v.strip()
                    if key_clean and val_clean:
                        current[key_clean] = val_clean
            if name is None:
                if norm_mac not in current:
                    raise ValueError(f"Kayıtlı etiket bulunamadı: {norm_mac}")
                current.pop(norm_mac, None)
            else:
                clean = _clean_name(name)
                if not clean:
                    raise ValueError("Geçerli bir cihaz etiketi gerekli")
                current[norm_mac] = clean
            _atomic_write_json(aliases_path, dict(sorted(current.items())), mode=file_mode)
            return current
        finally:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Network Intelligence sync & reporting")
    ap.add_argument("action", nargs="?", default="sync",
                    choices=("sync", "report", "pending", "ack", "trust", "untrust", "aliases"))
    ap.add_argument("--self-check", action="store_true")
    ap.add_argument("--notify", action="store_true")
    ap.add_argument("--remote-dir", default=os.environ.get("REMOTE_DIR", os.path.expanduser("~/pi-gateway")))
    ap.add_argument("--db", default="/var/lib/pi-gateway/network-intel.db")
    ap.add_argument("--summary", default="/var/lib/pi-gateway/network-intel-summary.json")
    ap.add_argument("--prom", default="/var/lib/pi-gateway/metrics/pi_gateway_net_intel.prom")
    ap.add_argument("--mac", default="")
    ap.add_argument("--name", default="")
    args = ap.parse_args(argv)

    if args.self_check:
        _self_check()
        return 0
    if args.action == "report":
        print(format_report(Path(args.summary), Path(args.db)))
        return 0

    aliases_path = Path(os.environ.get("ADGUARD_CLIENT_ALIASES_PATH", "/var/lib/pi-gateway/client-aliases.json"))
    if args.action == "aliases":
        aliases = _load_aliases(aliases_path)
        mac_items = sorted((k, v) for k, v in aliases.items() if _norm_mac(k))
        ip_items = sorted((k, v) for k, v in aliases.items() if not _norm_mac(k))
        if not mac_items and not ip_items:
            print("Kayıtlı cihaz etiketi yok.")
        else:
            if mac_items:
                print(f"Güvenilir MAC etiketleri ({len(mac_items)} — trust=trusted):")
                for k, v in mac_items:
                    print(f"• {k} -> {v}")
            else:
                print("Güvenilir MAC etiketi yok (0).")
            if ip_items:
                print(f"IP görünen adları ({len(ip_items)} — yalnızca adlandırma, güven etiketi değil):")
                for k, v in ip_items:
                    print(f"• {k} -> {v}")
        return 0

    if args.action in {"trust", "untrust"}:
        try:
            updated = set_alias(aliases_path, args.mac, args.name if args.action == "trust" else None)
        except ValueError as exc:
            print(f"[network-intel] HATA: {exc}", file=sys.stderr)
            return 2
        verb = f"güvenilir olarak etiketlendi: {_norm_mac(args.mac)} -> {updated[_norm_mac(args.mac)]}" if args.action == "trust" else f"etiketi kaldırıldı: {_norm_mac(args.mac)}"
        print(f"[network-intel] Cihaz {verb}")

    min_seen = int(os.environ.get("NET_INTEL_MIN_SEEN") or 2)
    cooldown = int(os.environ.get("NET_INTEL_ALERT_COOLDOWN_SEC") or 43200)
    netalert_enabled = (os.getenv("ENABLE_NETALERTX") or "false") == "true"
    if args.action in {"pending", "ack"}:
        mode = "ro" if args.action == "pending" else "rw"
        with closing(sqlite3.connect(Path(args.db).resolve().as_uri() + f"?mode={mode}", uri=True)) as con:
            now = datetime.now(timezone.utc)
            if args.action == "ack":
                acknowledge(con, json.load(sys.stdin)["keys"], now)
                return 0
            batch = pending_alerts(con, now, min_seen, cooldown, netalert_enabled)[:5]
            if batch:
                lines = [f"Ağda {len(batch)} etiketsiz cihaz gözlendi:"]
                for item in batch:
                    tag = "özel MAC" if item["privacy_mac"] else "MAC"
                    lines.append(f"• {tag} …:{item['mac'][-5:]} · {item['seen_count']} ölçüm")
                print(json.dumps({"keys": [a["device_key"] for a in batch], "plain": "\n".join(lines)}))
        return 0

    remote = Path(args.remote_dir)
    _env_keys = ("MODEM_INVENTORY_ENABLED", "ENABLE_NETALERTX", "LAN_GATEWAY", "PI_STATIC_IP", "LAN_SUBNET_CIDR")
    env_file = remote / ".env"
    if any(k not in os.environ for k in _env_keys) and env_file.is_file():
        try:
            for raw in env_file.read_text(encoding="utf-8").splitlines():
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k = k.strip()
                if k in _env_keys and k not in os.environ:
                    os.environ[k] = v.strip().strip('"').strip("'")
        except OSError:
            pass
    netalert_enabled = (os.getenv("ENABLE_NETALERTX") or "false") == "true"
    summary, alerts = sync(
        db_path=Path(args.db),
        summary_path=Path(args.summary),
        prom_path=Path(args.prom),
        modem_path=Path(os.environ.get("MODEM_INVENTORY_PATH") or remote / "data/modem-inventory.json"),
        netalert_db=Path(os.environ.get("NETALERTX_DB") or remote / "data/netalertx/db/app.db"),
        modem_enabled=os.getenv("MODEM_INVENTORY_ENABLED", "false") == "true",
        netalert_enabled=netalert_enabled,
        aliases_path=aliases_path,
        coverage_path=Path(os.environ.get("ADGUARD_DNS_COVERAGE_STATE_PATH", "/var/lib/pi-gateway/dns-coverage-state.json")),
        gateway_ip=os.environ.get("LAN_GATEWAY", "192.168.1.1"),
        pi_ip=os.environ.get("PI_STATIC_IP", ""),
        lan_subnet=os.environ.get("LAN_SUBNET_CIDR", ""),
        min_seen_alert=min_seen,
        alert_cooldown_sec=cooldown,
    )
    if args.notify and alerts:
        print(json.dumps({"alerts": alerts, "summary": summary}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
