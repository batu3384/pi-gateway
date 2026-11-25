#!/usr/bin/env python3
"""NetAlertX Events — yeni cihaz / offline okuma, state, format."""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
import unicodedata
from datetime import datetime, timezone
from typing import Any

from modem_inventory import load_modem_inventory, modem_device, modem_name

STATE_VERSION = 3
SKIP_MACS = frozenset({"internet"})
NOISE_MAC_PREFIXES = ("01:", "33:", "ff:")
BAD_NAMES = frozenset({
    "",
    "?",
    "(name not found)",
    "(unknown)",
    "unknown",
    "unknown device",
    "localhost",
    "n/a",
    "-",
})
STREAMS = {
    "new_device": "New Device",
    "offline": "Disconnected",
}


def _parse_ts(ts: int | float | str | None) -> float | None:
    if ts is None:
        return None
    if isinstance(ts, (int, float)):
        return float(ts)
    raw = str(ts).strip()
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError:
        pass
    norm = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
    for cand in (norm, norm.replace(" ", "T", 1)):
        try:
            dt = datetime.fromisoformat(cand)
            if dt.tzinfo is None:
                dt = dt.astimezone()
            return dt.timestamp()
        except ValueError:
            continue
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y.%m.%d %H:%M:%S"):
        try:
            return datetime.strptime(raw[:19], fmt).astimezone().timestamp()
        except ValueError:
            continue
    return None


def _ts_local(ts: int | float | str | None) -> str:
    t = _parse_ts(ts)
    if t is None:
        return "?"
    return datetime.fromtimestamp(t).strftime("%d.%m.%Y %H:%M")


def _is_privacy_mac(mac: str) -> bool:
    parts = (mac or "").strip().lower().split(":")
    if len(parts) != 6:
        return False
    try:
        return (int(parts[0], 16) & 0x02) != 0
    except ValueError:
        return False


def suggest_display_name(
    name: str | None,
    vendor: str | None,
    dtype: str | None,
    ip: str | None,
    mac: str | None,
) -> str:
    ip = (ip or "").strip()
    mac = (mac or "").strip()
    name = (name or "").strip()
    vendor = (vendor or "").strip()
    dtype = (dtype or "").strip()

    if ip == "192.168.1.1":
        return "Router (ZTE)"
    if name and name.lower() not in BAD_NAMES and not name.startswith("192.168."):
        return name
    if mac in SKIP_MACS:
        return mac
    vl = vendor.lower()
    if "raspberry" in vl:
        return "Pi Gateway"
    if dtype == "Gateway" and "zte" in vl:
        return "Router (ZTE)"
    if "apple" in vl:
        return "Apple iPhone/iPad" if dtype == "Phone" else "Apple cihaz"
    if "samjin" in vl or "samsung" in vl:
        return "Samsung akıllı cihaz"
    if "locally administered" in vl or _is_privacy_mac(mac or ""):
        return "Gizlilik MAC (iPhone/Android/Mac)"
    if vendor and vendor not in ("(Unknown: locally administered)",):
        short = vendor.split(",")[0].strip()
        return f"{short} ({ip})" if ip else short
    if dtype:
        return f"{dtype} ({ip})" if ip else dtype
    return f"Cihaz {ip}" if ip else "Bilinmeyen cihaz"


def _is_noise_mac(mac: str, *, new_device: bool = False) -> bool:
    """Gizlilik/multicast MAC — yeni cihaz bildiriminde gürültü."""
    mac = (mac or "").strip().lower()
    if not mac or mac in SKIP_MACS:
        return True
    if new_device and _is_privacy_mac(mac):
        return True
    if new_device:
        for prefix in NOISE_MAC_PREFIXES:
            if mac.startswith(prefix):
                return True
    return False


def _open_db(path: str) -> sqlite3.Connection:
    try:
        return sqlite3.connect(f"file:{path}?mode=ro", timeout=1.5, uri=True)
    except sqlite3.OperationalError as exc:
        msg = str(exc).lower()
        if "unable to open database" in msg:
            print(
                "[netalert-devices] HATA: NetAlertX veritabani okunamadi (dosya izni). "
                "Cozum: bash scripts/pi/ensure-netalert-db-access.sh",
                file=sys.stderr,
            )
        else:
            print(f"[netalert-devices] HATA: veritabani: {exc}", file=sys.stderr)
        raise


def _empty_state() -> dict[str, Any]:
    return {
        "version": STATE_VERSION,
        "streams": {k: {"last_rowid": 0} for k in STREAMS},
    }


def _migrate_state(data: dict[str, Any]) -> dict[str, Any] | None:
    ver = data.get("version")
    if ver == STATE_VERSION:
        st = _empty_state()
        for stream in STREAMS:
            cur = (data.get("streams") or {}).get(stream) or {}
            st["streams"][stream]["last_rowid"] = int(cur.get("last_rowid") or 0)
        if data.get("bootstrapped_at"):
            st["bootstrapped_at"] = data["bootstrapped_at"]
        return st
    if ver == 2:
        st = _empty_state()
        st["streams"]["new_device"]["last_rowid"] = int(data.get("last_event_rowid") or 0)
        if data.get("bootstrapped_at"):
            st["bootstrapped_at"] = data["bootstrapped_at"]
        st["pending_offline_seed"] = True
        return st
    return None


def load_state(path: str) -> tuple[dict[str, Any] | None, str | None]:
    """Return (state, error). None state + error => bootstrap gerekli."""
    try:
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
        if not isinstance(raw, dict):
            return None, "state:not-object"
        ver = raw.get("version")
        if ver == STATE_VERSION:
            st = _empty_state()
            for stream in STREAMS:
                cur = (raw.get("streams") or {}).get(stream) or {}
                st["streams"][stream]["last_rowid"] = int(cur.get("last_rowid") or 0)
            if raw.get("bootstrapped_at"):
                st["bootstrapped_at"] = raw["bootstrapped_at"]
            if raw.get("pending_offline_seed"):
                st["pending_offline_seed"] = True
            return st, None
        if ver == 2:
            migrated = _migrate_state(raw)
            if migrated:
                save_state(path, migrated)
                return migrated, None
        return None, "state:bad-version"
    except FileNotFoundError:
        return None, "state:missing"
    except (OSError, json.JSONDecodeError) as exc:
        return None, f"state:corrupt:{exc}"


def save_state(path: str, state: dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)
        f.write("\n")
    os.replace(tmp, path)


def max_event_rowid(con: sqlite3.Connection, event_type: str | None = None) -> int:
    if event_type:
        row = con.execute(
            "SELECT COALESCE(MAX(rowid), 0) FROM Events WHERE eveEventType=?",
            (event_type,),
        ).fetchone()
    else:
        row = con.execute("SELECT COALESCE(MAX(rowid), 0) FROM Events").fetchone()
    return int(row[0] or 0)


def bootstrap_state(db_path: str, state_path: str) -> None:
    con = _open_db(db_path)
    state = _empty_state()
    for stream, ev_type in STREAMS.items():
        state["streams"][stream]["last_rowid"] = max_event_rowid(con, ev_type)
    state["bootstrapped_at"] = datetime.now(timezone.utc).isoformat()
    con.close()
    save_state(state_path, state)


def commit_rowid(state_path: str, stream: str, max_rowid: int) -> None:
    if stream not in STREAMS:
        raise ValueError(f"unknown stream: {stream}")
    state, err = load_state(state_path)
    if state is None:
        raise RuntimeError(f"commit without state: {err}")
    cur = int(state["streams"][stream].get("last_rowid") or 0)
    if max_rowid > cur:
        state["streams"][stream]["last_rowid"] = max_rowid
        save_state(state_path, state)


def online_devices(db_path: str, *, recency_sec: int = 900) -> list[dict[str, Any]]:
    """Homepage/Grafana kim-evde — Telegram yok."""
    con = _open_db(db_path)
    modem_inventory = load_modem_inventory()
    modem_by_mac = modem_inventory.get("devices_by_mac") or {}
    try:
        cols = {row[1] for row in con.execute("PRAGMA table_info(Devices)")}
        where = "COALESCE(devIsArchived, 0)=0"
        has_presence_col = False
        if "devPresentLastScan" in cols:
            where += " AND COALESCE(devPresentLastScan, 0)=1"
            has_presence_col = True
        elif "devPresent" in cols:
            where += " AND COALESCE(devPresent, 0)=1"
            has_presence_col = True
        last_col = "devLastConnection" if "devLastConnection" in cols else "NULL"
        sql = f"""
            SELECT devMac, devName, devVendor, devType, devLastIP, {last_col}
            FROM Devices
            WHERE {where}
            ORDER BY devName COLLATE NOCASE
        """
        rows = con.execute(sql).fetchall()
        cutoff = time.time() - recency_sec
        candidates: list[tuple[tuple[int, int, int, float], dict[str, Any]]] = []
        for mac, name, vendor, dtype, ip, last_conn in rows:
            mac_s = (mac or "").strip().lower()
            if _is_noise_mac(mac_s):
                continue
            parsed_ts = _parse_ts(last_conn)
            if not has_presence_col and "devLastConnection" in cols:
                if parsed_ts is None or parsed_ts < cutoff:
                    continue
            ip_s = (ip or "").strip()
            modem_record = modem_device(modem_inventory, mac_s, ip_s)
            modem_label = modem_name(modem_inventory, mac_s, ip_s)
            name_source = "zte-h3600p" if modem_label else "netalertx"
            privacy = bool(modem_record.get("privacy_mac", _is_privacy_mac(mac_s)))
            if privacy and name_source != "zte-h3600p" and not has_presence_col:
                continue
            display = suggest_display_name(modem_label or name, vendor, dtype, ip_s, mac_s)
            mac_in_modem = 1 if (mac_s and mac_s in modem_by_mac) else 0
            score = (
                mac_in_modem,
                0 if privacy else 1,
                1 if name_source == "zte-h3600p" else 0,
                float(parsed_ts or 0.0),
            )
            item = {
                "mac": mac_s,
                "name": display,
                "ip": ip_s,
                "vendor": (vendor or "").strip() or "?",
                "name_source": name_source,
                "inventory_source": modem_record.get("source", ""),
                "inventory_confidence": modem_record.get("confidence", ""),
                "privacy_mac": privacy,
                "inventory_last_seen": modem_record.get("last_seen", ""),
            }
            candidates.append((score, item))

        by_ip: dict[str, tuple[tuple[int, int, int, float], dict[str, Any]]] = {}
        no_ip: list[dict[str, Any]] = []
        for score, item in candidates:
            ip_s = item["ip"]
            if not ip_s:
                no_ip.append(item)
                continue
            cur = by_ip.get(ip_s)
            if cur is None or score > cur[0]:
                by_ip[ip_s] = (score, item)

        out = [pair[1] for pair in by_ip.values()] + no_ip
        out.sort(key=lambda d: d["name"].lower())
        return out
    finally:
        con.close()


def fetch_device(con: sqlite3.Connection, mac: str) -> dict[str, Any] | None:
    row = con.execute(
        """
        SELECT devName, devVendor, devType, devLastIP, devSourcePlugin,
               devFirstConnection, devLastConnection, devFQDN
        FROM Devices
        WHERE devMac=? AND COALESCE(devIsArchived, 0)=0
        """,
        (mac,),
    ).fetchone()
    if not row:
        return None
    name, vendor, dtype, ip, source, first_ts, last_ts, fqdn = row
    inventory = load_modem_inventory()
    modem_record = modem_device(inventory, mac, ip)
    modem_label = modem_name(inventory, mac, ip)
    display = suggest_display_name(modem_label or name, vendor, dtype, ip, mac)
    return {
        "name": display,
        "vendor": (vendor or "").strip() or "?",
        "type": (dtype or "").strip() or "?",
        "ip": (ip or "").strip() or "?",
        "source": (source or "").strip() or "?",
        "name_source": "zte-h3600p" if modem_label else "netalertx",
        "inventory_source": modem_record.get("source", ""),
        "inventory_confidence": modem_record.get("confidence", ""),
        "privacy_mac": bool(modem_record.get("privacy_mac", _is_privacy_mac(mac))),
        "inventory_last_seen": modem_record.get("last_seen", ""),
        "first_seen": _ts_local(first_ts),
        "last_seen": _ts_local(last_ts),
        "fqdn": (fqdn or "").strip(),
    }


def device_from_event(
    con: sqlite3.Connection,
    rowid: int,
    mac: str,
    ip: str,
    event_ts: int | float | str | None,
    event_info: str | None,
) -> dict[str, Any] | None:
    mac = (mac or "").strip().lower()
    if not mac or mac in SKIP_MACS:
        return None
    ip = (ip or "").strip()
    if ip in ("", "0.0.0.0"):
        ip = "?"

    dev = fetch_device(con, mac)
    if dev:
        name = dev["name"]
        vendor = dev["vendor"]
        dtype = dev["type"]
        source = dev["source"]
        inventory_source = dev.get("inventory_source", "")
        inventory_confidence = dev.get("inventory_confidence", "")
        privacy_mac = dev.get("privacy_mac", _is_privacy_mac(mac))
        inventory_last_seen = dev.get("inventory_last_seen", "")
        first_seen = dev["first_seen"]
        last_seen = dev.get("last_seen") or "?"
        if last_seen == "?" and event_ts is not None:
            last_seen = _ts_local(event_ts)
        fqdn = dev.get("fqdn") or ""
    else:
        info = (event_info or "").strip()
        vendor = info if info and info not in ("(Unknown)",) else "?"
        dtype = "?"
        source = "?"
        inventory_source = ""
        inventory_confidence = ""
        privacy_mac = _is_privacy_mac(mac)
        inventory_last_seen = ""
        first_seen = _ts_local(event_ts)
        last_seen = first_seen
        name = suggest_display_name(None, vendor, dtype, ip, mac)
        fqdn = ""

    return {
        "mac": mac,
        "ip": ip,
        "name": name,
        "vendor": vendor,
        "type": dtype,
        "source": source,
        "inventory_source": inventory_source,
        "inventory_confidence": inventory_confidence,
        "privacy_mac": privacy_mac,
        "inventory_last_seen": inventory_last_seen,
        "first_seen": first_seen,
        "last_seen": last_seen,
        "fqdn": fqdn,
        "event_rowid": rowid,
        "event_info": (event_info or "").strip(),
    }


def repair_stream_cursors(state_path: str, db_path: str) -> None:
    """v2 migrate sonrası offline geçmiş flood — tek seferlik cursor seed."""
    state, err = load_state(state_path)
    if state is None or not state.pop("pending_offline_seed", False):
        return
    con = _open_db(db_path)
    state["streams"]["offline"]["last_rowid"] = max_event_rowid(con, "Disconnected")
    con.close()
    save_state(state_path, state)


def poll_stream(
    db_path: str,
    state_path: str,
    stream: str,
) -> tuple[list[dict[str, Any]], int, str | None]:
    if stream not in STREAMS:
        raise ValueError(stream)
    event_type = STREAMS[stream]

    state, err = load_state(state_path)
    if state is None:
        return [], 0, err

    con = _open_db(db_path)
    last = int(state["streams"][stream].get("last_rowid") or 0)
    rows = con.execute(
        """
        SELECT rowid, eveMac, eveIp, eveDateTime, eveAdditionalInfo
        FROM Events
        WHERE eveEventType=? AND rowid>?
        ORDER BY rowid ASC
        """,
        (event_type, last),
    ).fetchall()

    devices: list[dict[str, Any]] = []
    by_mac: dict[str, dict[str, Any]] = {}
    max_rowid = last
    for rowid, mac, ip, event_ts, info in rows:
        max_rowid = max(max_rowid, int(rowid))
        if stream == "new_device" and _is_noise_mac(mac, new_device=True):
            continue
        dev = device_from_event(con, int(rowid), mac, ip, event_ts, info)
        if dev:
            if stream == "offline":
                by_mac[dev["mac"]] = dev
            else:
                by_mac[dev["mac"]] = dev

    if stream == "offline" and by_mac:
        devices = sorted(by_mac.values(), key=lambda d: int(d["event_rowid"]))
    elif stream == "new_device" and by_mac:
        devices = sorted(by_mac.values(), key=lambda d: int(d["event_rowid"]))

    con.close()
    return devices, max_rowid, None


def _devices_panel_url() -> str:
    remote_dir = os.environ.get("REMOTE_DIR", os.path.expanduser("~/pi-gateway"))
    panels = os.path.join(remote_dir, "scripts/lib/telegram-panels.py")
    if not os.path.isfile(panels):
        return ""
    try:
        return subprocess.check_output(
            [sys.executable, panels, "panel_url", "devices"],
            text=True,
            timeout=5,
            stderr=subprocess.DEVNULL,
            env=os.environ,
        ).strip()
    except (subprocess.SubprocessError, OSError, ValueError):
        return ""


def _plain_header() -> list[str]:
    return [
        "📋 Ağ Bildirimi",
        datetime.now().strftime("%d.%m.%Y %H:%M"),
        "",
    ]


def _plain_footer(*, offline: bool) -> list[str]:
    panel = _devices_panel_url()
    blocks: list[str] = ["", "Ne yapmalı?"]
    if offline:
        if panel:
            blocks.append(f"• Durum: {panel}")
        blocks.append("• Beklenen cihazsa sorun yok; tanımıyorsan incele.")
    else:
        blocks.append("• Tanımıyorsan ağ cihazları panelinden incele.")
        if panel:
            blocks.append(f"• Durum: {panel}")
    return blocks


_LABEL_DISALLOWED = re.compile(r"[^\w .,:;()\[\]@+/'#&-]", re.UNICODE)
_LABEL_FIELDS = ("name", "vendor", "type", "source", "fqdn", "inventory_source", "inventory_confidence")


def _safe_label(value: Any, limit: int = 48) -> str:
    """Device names come from DHCP/mDNS and are attacker-controlled: keep a short, inert label."""
    text = unicodedata.normalize("NFKC", str(value or ""))
    text = "".join(ch for ch in text if unicodedata.category(ch)[0] != "C")
    text = re.sub(r"\s+", " ", _LABEL_DISALLOWED.sub("", text)).strip()
    return text[: limit - 1] + "…" if len(text) > limit else text


def _sanitize_device(device: dict[str, Any]) -> dict[str, Any]:
    clean = dict(device)
    for field in _LABEL_FIELDS:
        if clean.get(field):
            clean[field] = _safe_label(clean[field])
    return clean


def format_new_plain(devices: list[dict[str, Any]]) -> str:
    devices = [_sanitize_device(d) for d in devices]
    if not devices:
        return ""
    n = len(devices)
    headline = (
        "Ev ağında yeni cihaz görüldü."
        if n == 1
        else f"Ev ağında {n} yeni cihaz görüldü."
    )
    blocks: list[str] = _plain_header() + [headline, ""]
    for i, d in enumerate(devices, 1):
        prefix = f"{i}. " if n > 1 else ""
        lines = [
            f"{prefix}Cihaz: {d['name']}",
            f"IP: {d['ip']}",
            f"MAC: `{d['mac']}`",
        ]
        if d.get("type") and d["type"] != "?":
            lines.append(f"Tür: {d['type']}")
        if d.get("vendor") and d["vendor"] not in ("?", "(Unknown)"):
            lines.append(f"Üretici: {d['vendor']}")
        if d.get("source") and d["source"] != "?":
            lines.append(f"Kaynak: {d['source']}")
        if d.get("inventory_source"):
            confidence = d.get("inventory_confidence") or "?"
            lines.append(f"Modem kanıtı: {d['inventory_source']} ({confidence})")
        if d.get("privacy_mac"):
            lines.append("Gizlilik MAC: evet")
        lines.append(f"İlk görülme: {d['first_seen']}")
        if d.get("fqdn"):
            lines.append(f"FQDN: {d['fqdn']}")
        blocks.append("\n".join(lines))
        blocks.append("")
    blocks.extend(_plain_footer(offline=False))
    return "\n".join(blocks).rstrip()


def format_offline_plain(devices: list[dict[str, Any]]) -> str:
    devices = [_sanitize_device(d) for d in devices]
    if not devices:
        return ""
    n = len(devices)
    headline = (
        "Ev ağında bir cihaz yanıt vermiyor."
        if n == 1
        else f"Ev ağında {n} cihaz yanıt vermiyor."
    )
    blocks: list[str] = _plain_header() + [headline, ""]
    for i, d in enumerate(devices, 1):
        prefix = f"{i}. " if n > 1 else ""
        lines = [
            f"{prefix}{d['name']}",
            f"Son IP: {d['ip']}",
            f"MAC: `{d['mac']}`",
        ]
        last_seen = d.get("last_seen") or "?"
        if last_seen != "?":
            lines.append(f"Son görülme: {last_seen}")
        if d.get("inventory_source"):
            confidence = d.get("inventory_confidence") or "?"
            lines.append(f"Modem kanıtı: {d['inventory_source']} ({confidence})")
        if d.get("privacy_mac"):
            lines.append("Gizlilik MAC: evet")
        blocks.append("\n".join(lines))
        blocks.append("")
    blocks.extend(_plain_footer(offline=True))
    return "\n".join(blocks).rstrip()


def format_html_detail(devices: list[dict[str, Any]], *, offline: bool = False) -> str:
    devices = [_sanitize_device(d) for d in devices]
    if not devices:
        return ""
    parts: list[str] = []
    for i, d in enumerate(devices, 1):
        title = d["name"] if len(devices) == 1 else f"{i}. {d['name']}"
        chunk = [
            f"<b>{_esc(title)}</b>",
            f"IP: <code>{_esc(d['ip'])}</code>",
            f"MAC: <code>{_esc(d['mac'])}</code>",
        ]
        if offline:
            last_seen = d.get("last_seen") or "?"
            if last_seen != "?":
                chunk.append(f"Son görülme: {_esc(last_seen)}")
            if d.get("inventory_source"):
                confidence = _esc(d.get("inventory_confidence") or "?")
                chunk.append(
                    "Modem kanıtı: "
                    f"{_esc(d['inventory_source'])} ({confidence})"
                )
            if d.get("privacy_mac"):
                chunk.append("Gizlilik MAC: evet")
        else:
            meta: list[str] = []
            if d.get("type") and d["type"] != "?":
                meta.append(_esc(d["type"]))
            if d.get("vendor") and d["vendor"] not in ("?", "(Unknown)"):
                meta.append(_esc(d["vendor"]))
            if meta:
                chunk.append("Tür: " + " · ".join(meta))
            if d.get("source") and d["source"] != "?":
                chunk.append(f"Kaynak: {_esc(d['source'])}")
            if d.get("inventory_source"):
                confidence = _esc(d.get("inventory_confidence") or "?")
                chunk.append(
                    "Modem kanıtı: "
                    f"{_esc(d['inventory_source'])} ({confidence})"
                )
            if d.get("privacy_mac"):
                chunk.append("Gizlilik MAC: evet")
            chunk.append(f"İlk görülme: {_esc(d['first_seen'])}")
            if d.get("fqdn"):
                chunk.append(f"FQDN: {_esc(d['fqdn'])}")
        parts.append("\n".join(chunk))
    return "\n\n".join(parts)


def _esc(text: str) -> str:
    return (
        str(text)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def build_envelope(
    db_path: str,
    state_path: str,
    stream: str,
) -> dict[str, Any]:
    repair_stream_cursors(state_path, db_path)
    devices, max_rowid, err = poll_stream(db_path, state_path, stream)
    offline = stream == "offline"
    plain_fn = format_offline_plain if offline else format_new_plain
    plain = plain_fn(devices) if devices else ""
    return {
        "stream": stream,
        "count": len(devices),
        "max_rowid": max_rowid,
        "devices": devices,
        "plain": plain,
        "html_detail": format_html_detail(devices, offline=offline) if devices else "",
        "state_error": err,
    }


def _self_check() -> None:
    import tempfile

    with tempfile.TemporaryDirectory() as td:
        db = os.path.join(td, "app.db")
        state = os.path.join(td, "state.json")
        con = sqlite3.connect(db)
        con.executescript(
            """
            CREATE TABLE Devices (
              devMac TEXT PRIMARY KEY, devName TEXT, devVendor TEXT, devType TEXT,
              devLastIP TEXT, devSourcePlugin TEXT, devFirstConnection REAL,
              devLastConnection REAL, devFQDN TEXT, devIsArchived INTEGER
            );
            CREATE TABLE Events (
              eveMac TEXT, eveIp TEXT, eveDateTime REAL, eveEventType TEXT,
              eveAdditionalInfo TEXT
            );
            """
        )
        now = time.time()
        con.execute(
            "INSERT INTO Devices VALUES (?,?,?,?,?,?,?,?,?,0)",
            ("aa:bb:cc:dd:ee:01", "?", "Apple, Inc.", "Phone", "192.0.2.50",
             "ARPSCAN", now - 60, now, None),
        )
        con.execute(
            "INSERT INTO Events VALUES (?,?,?,?,?)",
            ("internet", "0.0.0.0", now, "New Device", "(Unknown)"),
        )
        con.execute(
            "INSERT INTO Events VALUES (?,?,?,?,?)",
            ("aa:bb:cc:dd:ee:01", "192.0.2.50", now, "New Device", "(Unknown)"),
        )
        con.commit()
        con.close()

        bootstrap_state(db, state)
        env = build_envelope(db, state, "new_device")
        assert env["count"] == 0, "bootstrap sonrası bildirim olmamalı"

        con = sqlite3.connect(db)
        con.execute(
            "INSERT INTO Events VALUES (?,?,?,?,?)",
            ("bb:cc:dd:ee:ff:02", "192.168.1.51", now + 1, "New Device",
             "(Unknown: locally administered)"),
        )
        con.execute(
            "INSERT INTO Events VALUES (?,?,?,?,?)",
            ("aa:bb:cc:dd:ee:01", "192.168.1.50", now + 2, "Disconnected", ""),
        )
        con.commit()
        con.close()

        env = build_envelope(db, state, "new_device")
        assert env["count"] == 0, "gizlilik MAC bildirilmemeli"
        con = sqlite3.connect(db)
        con.execute(
            "INSERT INTO Events VALUES (?,?,?,?,?)",
            ("dd:ee:ff:00:11:04", "192.168.1.53", now + 2, "New Device", "TP-Link"),
        )
        con.commit()
        con.close()
        env = build_envelope(db, state, "new_device")
        assert env["count"] == 1, env
        assert "`dd:ee:ff:00:11:04`" in env["plain"], env["plain"]
        commit_rowid(state, "new_device", env["max_rowid"])
        env2 = build_envelope(db, state, "new_device")
        assert env2["count"] == 0

        off = build_envelope(db, state, "offline")
        assert off["count"] == 1, off
        assert "yanıt vermiyor" in off["plain"].lower() or "çevrimdışı" in off["plain"].lower()

        bad = os.path.join(td, "bad.json")
        with open(bad, "w", encoding="utf-8") as fh:
            fh.write('{"version": 99}')
        st, err = load_state(bad)
        assert st is None and err

        os.environ["REMOTE_DIR"] = td
        os.environ["MODEM_INVENTORY_PATH"] = os.path.join(
            td, "data", "modem-inventory.json"
        )
        os.makedirs(os.path.join(td, "data"), exist_ok=True)
        with open(os.path.join(td, "data", "modem-inventory.json"), "w", encoding="utf-8") as fh:
            json.dump(
                {
                    "schema_version": 1,
                    "fetched_at": datetime.now(timezone.utc).isoformat(),
                    "devices": [
                        {
                            "mac": "aa:bb:cc:dd:ee:01",
                            "ip": "192.0.2.50",
                            "name": "M2003J15SC",
                            "source": "topology:TOPOLOGY",
                            "confidence": "high",
                            "privacy_mac": False,
                            "last_seen": datetime.now(timezone.utc).isoformat(),
                        }
                    ],
                },
                fh,
            )
        home = online_devices(db)
        assert any(
            d["mac"] == "aa:bb:cc:dd:ee:01"
            and d["name"] == "M2003J15SC"
            and d["name_source"] == "zte-h3600p"
            and d["inventory_source"] == "topology:TOPOLOGY"
            and d["inventory_confidence"] == "high"
            and d["privacy_mac"] is False
            and d["inventory_last_seen"]
            for d in home
        ), home

        # NetAlertX v25 schema: devPresentLastScan + TEXT devLastConnection + duplicate IP dedup
        assert suggest_display_name("(unknown)", "Samsung Electronics", "Phone", "192.0.2.77", "10:11:12:13:14:15") == "Samsung akıllı cihaz"
        assert _ts_local("2026-11-18 09:45:00") == "18.11.2026 09:45"
        db25 = os.path.join(td, "app25.db")
        con25 = sqlite3.connect(db25)
        con25.executescript(
            """
            CREATE TABLE Devices (
              devMac TEXT PRIMARY KEY, devName TEXT, devVendor TEXT, devType TEXT,
              devLastIP TEXT, devLastConnection TEXT, devPresentLastScan INTEGER,
              devIsArchived INTEGER
            );
            """
        )
        con25.execute(
            "INSERT INTO Devices VALUES (?,?,?,?,?,?,?,0)",
            ("02:aa:bb:cc:dd:01", "(unknown)", "Local", "Phone", "192.0.2.50", "2026-11-18 09:45:00", 1),
        )
        con25.execute(
            "INSERT INTO Devices VALUES (?,?,?,?,?,?,?,0)",
            ("aa:bb:cc:dd:ee:01", "(unknown)", "Xiaomi", "Phone", "192.0.2.50", "2026-11-18 09:40:00", 1),
        )
        con25.execute(
            "INSERT INTO Devices VALUES (?,?,?,?,?,?,?,0)",
            ("cc:dd:ee:ff:00:11", "OfflineTV", "LG", "TV", "192.0.2.99", "2026-11-18 09:44:00", 0),
        )
        con25.commit()
        con25.close()
        home25 = online_devices(db25)
        assert len(home25) == 1, home25
        assert home25[0]["mac"] == "aa:bb:cc:dd:ee:01" and home25[0]["name"] == "M2003J15SC", home25

    print("[netalert-devices] self-check OK")


def main() -> int:
    ap = argparse.ArgumentParser(description="NetAlertX Events poll")
    ap.add_argument("--db", default="")
    ap.add_argument("--state", default="")
    ap.add_argument("--stream", choices=tuple(STREAMS), default="new_device")
    ap.add_argument("--bootstrap", action="store_true")
    ap.add_argument("--commit-rowid", type=int, default=0, metavar="N")
    ap.add_argument(
        "--emit",
        choices=("envelope", "plain"),
        default="envelope",
    )
    ap.add_argument("--self-check", action="store_true")
    ap.add_argument("--online-json", action="store_true")
    args = ap.parse_args()

    if args.self_check:
        _self_check()
        return 0

    if args.online_json:
        if not args.db:
            ap.error("--db required with --online-json")
        json.dump(online_devices(args.db), sys.stdout, ensure_ascii=False)
        sys.stdout.write("\n")
        return 0

    if not args.db or not args.state:
        ap.error("--db and --state required unless --self-check")

    if args.bootstrap:
        bootstrap_state(args.db, args.state)
        return 0

    if args.commit_rowid:
        commit_rowid(args.state, args.stream, args.commit_rowid)
        return 0

    payload = build_envelope(args.db, args.state, args.stream)
    if payload.get("state_error"):
        print(f"[netalert-devices] ERROR {payload['state_error']}", file=sys.stderr)
        return 2

    if args.emit == "plain":
        if payload["plain"]:
            sys.stdout.write(payload["plain"])
            sys.stdout.write("\n")
        return 0

    json.dump(payload, sys.stdout, ensure_ascii=False)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
