#!/usr/bin/env python3
"""Shared reader for the last atomic modem inventory snapshot."""
from __future__ import annotations

import ipaddress
import json
import os
import re
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from typing import Any

DEFAULT_STALE_SEC = 900
MAC_RE = re.compile(r"^(?:[0-9a-f]{2}:){5}[0-9a-f]{2}$", re.I)
BAD_NAMES = frozenset({"", "?", "(name not found)", "unknown", "unknown device", "n/a", "-"})


def _usable_name(value: Any) -> str:
    name = str(value or "").strip()
    if (
        not name
        or name.lower() in BAD_NAMES
        or name.startswith("192.168.")
        or MAC_RE.fullmatch(name.replace("-", ":"))
    ):
        return ""
    return name[:128]


def _normalise_mac(value: Any) -> str:
    mac = str(value or "").strip().lower().replace("-", ":")
    return mac if MAC_RE.fullmatch(mac) else ""


def _privacy_mac(mac: str) -> bool:
    try:
        return bool(int(mac.split(":", 1)[0], 16) & 0x02)
    except (ValueError, IndexError):
        return False


def _as_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _empty(path: str) -> dict[str, Any]:
    return {
        "path": path,
        "present": os.path.isfile(path),
        "fresh": False,
        "age": None,
        "fetched_at": None,
        "by_ip": {},
        "by_mac": {},
        "mac_by_ip": {},
        "devices_by_ip": {},
        "devices_by_mac": {},
        "ips": set(),
        "devices": [],
        "lan_dhcp": {},
        "system": {},
        "wan": {},
        "lan_ports": [],
        "wifi": {},
        "security": {},
        "dhcp_leases": [],
        "collection": {},
    }


def load_modem_inventory(path: str = "", stale_sec: int | None = None) -> dict[str, Any]:
    """Load snapshot and expose name plus provenance indexes.

    Stale or malformed snapshots remain readable for diagnostics but never
    provide fresh IP-based identity evidence.
    """
    resolved = path or os.environ.get("MODEM_INVENTORY_PATH") or os.path.join(
        os.environ.get("REMOTE_DIR", os.path.expanduser("~/pi-gateway")),
        "data",
        "modem-inventory.json",
    )
    snapshot = _empty(resolved)
    if stale_sec is None:
        try:
            stale_sec = int(
                os.environ.get("MODEM_INVENTORY_STALE_SEC", DEFAULT_STALE_SEC)
            )
        except (TypeError, ValueError):
            stale_sec = DEFAULT_STALE_SEC
    stale_sec = max(0, stale_sec)
    try:
        with open(resolved, encoding="utf-8") as handle:
            data = json.load(handle)
        if (
            not isinstance(data, dict)
            or data.get("schema_version") != 1
            or not isinstance(data.get("devices"), list)
        ):
            return snapshot
        fetched_at = datetime.fromisoformat(
            str(data.get("fetched_at", "")).replace("Z", "+00:00")
        )
        if fetched_at.tzinfo is None:
            return snapshot
        delta = datetime.now(timezone.utc).timestamp() - fetched_at.timestamp()
        if delta < 0:
            return snapshot
        age = max(0, int(delta))
    except (OSError, OverflowError, ValueError, TypeError, json.JSONDecodeError):
        return snapshot

    devices: list[dict[str, Any]] = []
    by_ip: dict[str, str] = {}
    by_mac: dict[str, str] = {}
    mac_by_ip: dict[str, str] = {}
    devices_by_ip: dict[str, dict[str, Any]] = {}
    devices_by_mac: dict[str, dict[str, Any]] = {}
    ips: set[str] = set()
    for raw in data["devices"]:
        if not isinstance(raw, dict) or not _as_bool(raw.get("active"), True):
            continue
        device = dict(raw)
        mac = _normalise_mac(device.get("mac"))
        ip = str(device.get("ip") or "").strip()
        name = _usable_name(device.get("name") or device.get("label"))
        if mac:
            device["mac"] = mac
        if ip:
            device["ip"] = ip
        if name:
            device["name"] = name
        elif "name" in device:
            device.pop("name", None)
        if not mac and not ip:
            continue
        device["privacy_mac"] = _as_bool(
            device.get("privacy_mac"), _privacy_mac(mac)
        )
        device.setdefault("confidence", "low" if not mac else "medium")
        device.setdefault("source", "zte-h3600p")
        device.setdefault("last_seen", data.get("fetched_at"))
        devices.append(device)
        if ip:
            ips.add(ip)
            if mac:
                mac_by_ip[ip] = mac
            devices_by_ip[ip] = device
            if name:
                by_ip[ip] = name
        if mac:
            devices_by_mac[mac] = device
            if name:
                by_mac[mac] = name

    snapshot.update(
        {
            "fresh": age <= stale_sec,
            "age": age,
            "fetched_at": data.get("fetched_at"),
            "devices": devices,
            "by_ip": by_ip,
            "by_mac": by_mac,
            "mac_by_ip": mac_by_ip,
            "devices_by_ip": devices_by_ip,
            "devices_by_mac": devices_by_mac,
            "ips": ips,
            "lan_dhcp": data.get("lan_dhcp") if isinstance(data.get("lan_dhcp"), dict) else {},
            "system": data.get("system") if isinstance(data.get("system"), dict) else {},
            "wan": data.get("wan") if isinstance(data.get("wan"), dict) else {},
            "lan_ports": data.get("lan_ports") if isinstance(data.get("lan_ports"), list) else [],
            "wifi": data.get("wifi") if isinstance(data.get("wifi"), dict) else {},
            "security": data.get("security") if isinstance(data.get("security"), dict) else {},
            "dhcp_leases": data.get("dhcp_leases") if isinstance(data.get("dhcp_leases"), list) else [],
            "collection": data.get("collection") if isinstance(data.get("collection"), dict) else {},
        }
    )
    return snapshot


def _fmt_duration(seconds: int) -> str:
    if seconds <= 0:
        return "?"
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    mins = rem // 60
    if days:
        return f"{days}g {hours}s"
    if hours:
        return f"{hours}s {mins}dk"
    return f"{mins}dk"


def _fmt_bytes(num: int) -> str:
    if num < 0:
        return "?"
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if num < 1024 or unit == "TiB":
            return f"{num:.1f} {unit}" if unit != "B" else f"{num} B"
        num = num / 1024
    return "?"


def dhcp_evidence(inventory: dict[str, Any], pi_ip: str) -> dict[str, int]:
    lan = inventory.get("lan_dhcp") if inventory.get("fresh") else None
    if not lan:
        return {}
    leases = lan.get("static_leases")
    lease_sec = lan.get("lease_sec")
    dns2 = lan.get("dns2")
    return {
        "reservations": len(leases) if isinstance(leases, list) else -1,
        "lease_sec": lease_sec if type(lease_sec) is int and lease_sec > 0 else -1,
        "dns1_is_pi": int(lan["dns1"] == pi_ip) if pi_ip and lan.get("dns1") else -1,
        "secondary_dns": int(dns2 not in ("", "0.0.0.0")) if isinstance(dns2, str) else -1,
    }


def modem_report(inventory: dict[str, Any], pi_ip: str) -> str:
    if not inventory.get("fresh"):
        return "Güncel modem envanteri yok. Son eşitleme sonucunu kontrol et."
    lan = inventory.get("lan_dhcp") or {}
    evidence = dhcp_evidence(inventory, pi_ip)
    lines = [f"Modem: {inventory['age']} saniye önce · {len(inventory['devices_by_mac'])} MAC kaydı (Pi dahil olabilir)."]
    collection = inventory.get("collection") or {}
    incomplete = [
        sec for sec in ("wifi", "lan", "dhcp", "wan")
        if isinstance(collection.get(sec), dict) and collection[sec].get("complete") is False
    ]
    if incomplete:
        lines.append(f"Eksik toplama: {', '.join(incomplete)} (kısmi gözlem — görünmeyen cihazlar çevrimdışı sayılmaz).")
    sys_info = inventory.get("system") or {}
    if sys_info:
        model = sys_info.get("model") or "ZTE H3600P"
        fw = sys_info.get("software_ver") or "?"
        cpu = sys_info.get("cpu_pct", "?")
        mem = sys_info.get("mem_pct", "?")
        up = _fmt_duration(int(sys_info.get("uptime_sec") or 0))
        lines.append(f"Donanım: {model} ({fw}) · CPU %{cpu} · RAM %{mem} · Uptime {up}")
    wan = inventory.get("wan") or {}
    if wan:
        status = wan.get("conn_status") or wan.get("eth_status") or "?"
        speed = f"{wan['eth_speed_mbps']} Mbps {wan.get('eth_duplex', '')}".strip() if wan.get("eth_speed_mbps") else "?"
        rx = _fmt_bytes(int(wan.get("eth_rx_bytes") or 0))
        tx = _fmt_bytes(int(wan.get("eth_tx_bytes") or 0))
        wan_up = _fmt_duration(int(wan.get("uptime_sec") or 0))
        lines.append(f"WAN: {status} ({wan.get('wantype', '?')}) · {speed} · Uptime {wan_up} · ↓{rx} / ↑{tx}")
    lan_ports = [p for p in (inventory.get("lan_ports") or []) if isinstance(p, dict)]
    if lan_ports:
        up_ports = [f"{p['port']}({p.get('speed_mbps', '?')}M)" for p in lan_ports if str(p.get("status", "")).lower() == "up"]
        lines.append(f"LAN portları: {len(up_ports)}/{len(lan_ports)} aktif" + (f" ({', '.join(up_ports)})" if up_ports else ""))
    wifi = inventory.get("wifi") or {}
    radios = [r for r in (wifi.get("radios") or []) if isinstance(r, dict)]
    if radios:
        r_parts = [
            f"{r.get('band', '?')} ch{r.get('channel', '?')}/{r.get('bandwidth', '?')} {'açık' if r.get('enabled', True) else 'kapalı'}"
            for r in radios
        ]
        bs = wifi.get("band_steering")
        bs_txt = f" · Band steering: {'açık' if bs else 'kapalı'}" if isinstance(bs, bool) else ""
        lines.append(f"Wi-Fi: {' | '.join(r_parts)}{bs_txt}")
    sec = inventory.get("security") or {}
    if sec:
        fw_txt = "açık" if sec.get("wan_firewall") else "kapalı"
        aa_txt = "açık" if sec.get("anti_attack") else "kapalı"
        upnp = sec.get("upnp_mappings", "?")
        lines.append(f"Güvenlik: WAN firewall {fw_txt} · Anti-attack {aa_txt} · UPnP port: {upnp}")
    if not evidence:
        lines.append("DHCP ayarları okunamadı.")
        return "\n".join(lines)
    for key, label in (("server_enable", "DHCP sunucusu"), ("relay_enable", "DHCP relay")):
        if type(lan.get(key)) is bool:
            lines.append(f"{label}: {'açık' if lan[key] else 'kapalı'}")
    if evidence["lease_sec"] > 0:
        lines.append(f"Kira süresi: {evidence['lease_sec']} saniye")
    if evidence["reservations"] >= 0:
        lines.append(f"DHCP rezervasyonu: {evidence['reservations']} · Aktif kira: {len(inventory.get('dhcp_leases') or [])}")
    try:
        start, end, pi = (ipaddress.IPv4Address(v) for v in (lan.get("pool_min"), lan.get("pool_max"), pi_ip))
    except ValueError:
        lines.append("Pi adresinin havuzdaki konumu bilinmiyor.")
    else:
        if start <= pi <= end:
            leases = lan["static_leases"] if evidence["reservations"] >= 0 else []
            reserved = any(isinstance(row, dict) and row.get("ip") == pi_ip for row in leases)
            lines.append("Pi adresi DHCP havuzunda; " + ("adres rezervasyonu var." if reserved else "rezervasyon görülmedi."))
        elif start <= end:
            lines.append("Pi adresi DHCP havuzunun dışında.")
    primary = {1: "Pi", 0: "Pi değil", -1: "bilinmiyor"}[evidence["dns1_is_pi"]]
    secondary = {1: "tanımlı", 0: "boş", -1: "bilinmiyor"}[evidence["secondary_dns"]]
    lines.append(f"Panelde birincil DNS {primary} · ikincil DNS {secondary}.")
    lines.append("Panel ayarı, verilen DHCP teklifini veya istemcinin kullandığı DNS’i doğrulamaz.")
    return "\n".join(lines)


def modem_clients_report(inventory: dict[str, Any]) -> str:
    if not inventory.get("fresh"):
        return "Güncel modem envanteri yok."
    devices = inventory.get("devices") or []
    lines = [f"Modem İstemcileri ({len(devices)} aktif · {inventory['age']} sn önce):"]
    for d in devices:
        name = d.get("name") or "Etiketsiz"
        ip = d.get("ip") or "?"
        mac = d.get("mac") or "?"
        net = d.get("network") or "?"
        port = d.get("port") or ""
        band = d.get("band") or ""
        conn = f"{band} {port}".strip() if band else (port or net)
        extras = []
        if type(d.get("rssi")) is int:
            extras.append(f"{d['rssi']} dBm")
        if d.get("link_rate_mbps"):
            extras.append(f"{int(round(float(d['link_rate_mbps'])))} Mbps")
        if d.get("online_duration_sec"):
            extras.append(f"süre {_fmt_duration(int(d['online_duration_sec']))}")
        if d.get("rx_bytes") or d.get("tx_bytes"):
            extras.append(f"bağlantı ↓{_fmt_bytes(int(d.get('rx_bytes') or 0))}/↑{_fmt_bytes(int(d.get('tx_bytes') or 0))}")
        if d.get("privacy_mac"):
            extras.append("özel-MAC")
        tail = " · ".join(extras)
        lines.append(f"• {name} ({ip} · {mac[-8:]}) [{conn}]" + (f" — {tail}" if tail else ""))
    leases = inventory.get("dhcp_leases") or []
    if leases:
        active_macs = {d.get("mac") for d in devices if d.get("mac")}
        inactive = [row for row in leases if row.get("mac") not in active_macs]
        if inactive:
            lines.append(f"Yakın geçmiş DHCP kiraları ({len(inactive)} çevrimdışı):")
            for row in inactive[:8]:
                lines.append(
                    f"  - {row.get('name') or 'Etiketsiz'} ({row.get('ip') or '?'} · {str(row.get('mac', '?'))[-8:]}) "
                    f"[{row.get('port') or '?'}] kalan {_fmt_duration(int(row.get('lease_remaining_sec') or 0))}"
                )
    return "\n".join(lines)


def modem_device(
    inventory: dict[str, Any], mac: str = "", ip: str = ""
) -> dict[str, Any]:
    """Return MAC match, or fresh IP match, with provenance metadata."""
    mac_key = _normalise_mac(mac)
    ip_key = str(ip or "").strip()
    by_mac = inventory.get("devices_by_mac") or {}
    by_ip = inventory.get("devices_by_ip") or {}
    device = by_mac.get(mac_key) if mac_key else None
    if device is None and inventory.get("fresh") and ip_key:
        candidate = by_ip.get(ip_key)
        if isinstance(candidate, dict):
            cand_mac = _normalise_mac(candidate.get("mac"))
            if not mac_key or not cand_mac or cand_mac == mac_key:
                device = candidate
    return device if isinstance(device, dict) else {}


def modem_name(inventory: dict[str, Any], mac: str = "", ip: str = "") -> str:
    device = modem_device(inventory, mac, ip)
    return _usable_name(device.get("name") or device.get("label"))


def self_check() -> None:
    with tempfile.TemporaryDirectory() as directory:
        path = os.path.join(directory, "modem-inventory.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(
                {
                    "schema_version": 1,
                    "fetched_at": (
                        datetime.now(timezone.utc) - timedelta(seconds=2)
                    ).isoformat(),
                    "devices": [
                        {
                            "mac": "AA-BB-CC-DD-EE-01",
                            "ip": "192.168.1.50",
                            "name": "Telefon",
                            "source": "topology:TOPOLOGY",
                            "confidence": "high",
                            "privacy_mac": "false",
                            "last_seen": "2026-08-29T09:00:00+00:00",
                        }
                    ],
                },
                handle,
            )
        inventory = load_modem_inventory(path)
        device = modem_device(inventory, ip="192.168.1.50")
        assert inventory["fresh"] and device["mac"] == "aa:bb:cc:dd:ee:01"
        assert device["privacy_mac"] is False
        assert modem_name(inventory, ip="192.168.1.50") == "Telefon"
        # Stale MAC on reused DHCP IP must NOT inherit current IP holder's identity
        assert not modem_device(inventory, mac="11:22:33:44:55:66", ip="192.168.1.50")
        assert inventory.get("lan_dhcp") == {}
        stale = load_modem_inventory(path, stale_sec=0)
        assert not stale["fresh"] and not modem_device(stale, ip="192.168.1.50")
    print("[modem-inventory] self-check OK")


if __name__ == "__main__":
    if "--self-check" in sys.argv:
        self_check()
    elif sys.argv[1:] == ["check"]:
        if not load_modem_inventory()["fresh"]:
            sys.exit("Modem envanteri eksik, geçersiz veya güncel değil.")
    elif sys.argv[1:] == ["report"]:
        print(modem_report(load_modem_inventory(), os.getenv("PI_STATIC_IP", "")))
    elif sys.argv[1:] == ["clients"]:
        print(modem_clients_report(load_modem_inventory()))
    else:
        sys.exit("Usage: modem_inventory.py check|report|clients|--self-check")
