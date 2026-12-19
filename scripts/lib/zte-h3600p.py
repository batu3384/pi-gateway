#!/usr/bin/env python3
"""ZTE H3600P telemetry collector and audited control adapter.

Firmware endpoints are private and can change without notice. Keep snapshot
collection fail-soft: a malformed or expired response must never replace the
last known snapshot. Control operations sign POST payloads with the session
RSA public key embedded by the router.
"""
from __future__ import annotations

import argparse
import base64
from contextlib import contextmanager
import fcntl
import hashlib
import ipaddress
import json
import os
import re
import secrets
import ssl
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from http.cookiejar import CookieJar
from pathlib import Path
from typing import Any, Iterator
from xml.etree import ElementTree as ET

SCHEMA_VERSION = 1
SUCCESS_MARKERS = frozenset({"", "OK", "SUCC", "SUCCESS"})
MAC_RE = re.compile(r"^(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}$", re.I)
IP_RE = re.compile(r"^(?:\d{1,3}\.){3}\d{1,3}$")
HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
FIELD_ALIASES = {
    "mac": "mac",
    "macaddr": "mac",
    "macaddress": "mac",
    "macaddrress": "mac",
    "admacaddress": "mac",
    "ip": "ip",
    "ipaddr": "ip",
    "ipaddress": "ip",
    "ipv4": "ip",
    "ipv4address": "ip",
    "ipv6address": "ipv6",
    "hostname": "name",
    "host": "name",
    "name": "name",
    "devname": "name",
    "aliasname": "port",
    "phyportname": "port",
    "label": "label",
    "networktype": "network",
    "accesstype": "network",
    "connectiontype": "network",
    "band": "band",
    "wifiband": "band",
    "frequency": "frequency",
    "channel": "channel",
    "essid": "ssid",
    "ssid": "ssid",
    "rssi": "rssi",
    "signalstrength": "rssi",
    "assocrate": "assoc_rate_kbps",
    "active": "active",
    "onlineduration": "online_duration_sec",
    "linktime": "link_time",
    "connecttime": "connect_time",
    "leasetime": "lease_time",
    "remainingleasetime": "lease_time",
    "expiredtime": "lease_remaining_sec",
    "rxbytes": "rx_bytes",
    "txbytes": "tx_bytes",
    "rxpkts": "rx_pkts",
    "txpkts": "tx_pkts",
}


class AdapterError(RuntimeError):
    """Expected router/session/response failure."""


def _is_session_timeout(payload: str) -> bool:
    """Recognize the modem error envelope, not JavaScript embedded in a page."""
    payload = payload.lstrip("\ufeff \r\n\t")
    if not re.match(r"(?:<\?xml[^?]*\?>\s*)?<ajax_response_xml_root(?:\s|>)", payload, re.IGNORECASE):
        return False
    try:
        root = _safe_xml_fromstring(payload)
    except AdapterError:
        return False
    return any(
        _local_name(child.tag).casefold() == "if_errorstr"
        and re.sub(r"\s+", "", child.text or "").casefold() == "sessiontimeout"
        for child in root
    )


def _page_session_token(html: str) -> str:
    match = re.search(r'_sessionTmpToken\s*=\s*"((?:\\x[0-9a-fA-F]{2})+)"', html)
    if match:
        try:
            return bytes.fromhex(match.group(1).replace("\\x", "")).decode("ascii")
        except ValueError:
            return ""
    match = re.search(r'_sessionTmpToken\s*=\s*"([^"]+)"', html)
    return match.group(1) if match else ""


def _extract_public_key_pem(html: str) -> str:
    match = re.search(r"(-----BEGIN PUBLIC KEY-----.*?-----END PUBLIC KEY-----)", html, re.S)
    return match.group(1).replace("\\n", "\n") if match else ""


def _parse_spki_rsa(pem: str) -> tuple[int, int]:
    """Decode RSA (n, e) from a SubjectPublicKeyInfo PEM using stdlib only."""
    b64 = "".join(
        line.strip()
        for line in pem.replace("\\n", "\n").splitlines()
        if line.strip() and not line.startswith("-----")
    )
    try:
        der = base64.b64decode(b64)
    except (ValueError, TypeError) as exc:
        raise AdapterError("invalid router public key PEM") from exc

    def read_tlv(buf: bytes, pos: int) -> tuple[int, bytes, int]:
        if pos + 2 > len(buf):
            raise AdapterError("truncated ASN.1 structure")
        tag = buf[pos]
        pos += 1
        length = buf[pos]
        pos += 1
        if length & 0x80:
            n_len = length & 0x7F
            if n_len == 0 or pos + n_len > len(buf):
                raise AdapterError("invalid ASN.1 length")
            length = int.from_bytes(buf[pos : pos + n_len], "big")
            pos += n_len
        if pos + length > len(buf):
            raise AdapterError("ASN.1 value out of bounds")
        return tag, buf[pos : pos + length], pos + length

    tag, outer, _ = read_tlv(der, 0)
    if tag != 0x30:
        raise AdapterError("unexpected SPKI outer tag")
    _, _, pos = read_tlv(outer, 0)
    tag_b, bitstr, _ = read_tlv(outer, pos)
    if tag_b != 0x03 or len(bitstr) < 2 or bitstr[0] != 0:
        raise AdapterError("unexpected SPKI bitstring")
    tag_r, rsa_seq, _ = read_tlv(bitstr, 1)
    if tag_r != 0x30:
        raise AdapterError("unexpected RSA key sequence")
    tag_n, n_bytes, pos2 = read_tlv(rsa_seq, 0)
    tag_e, e_bytes, _ = read_tlv(rsa_seq, pos2)
    if tag_n != 0x02 or tag_e != 0x02:
        raise AdapterError("unexpected RSA integer tags")
    n = int.from_bytes(n_bytes, "big")
    e = int.from_bytes(e_bytes, "big")
    if n <= 0 or e <= 1:
        raise AdapterError("invalid RSA modulus/exponent")
    return n, e


def _rsa_pkcs1v15_encrypt_b64(pem: str, text: str) -> str:
    n, e = _parse_spki_rsa(pem)
    k = (n.bit_length() + 7) // 8
    msg = text.encode("utf-8")
    pad_len = k - len(msg) - 3
    if pad_len < 8:
        raise AdapterError("payload too large for router RSA key")
    ps = bytearray()
    while len(ps) < pad_len:
        b = secrets.token_bytes(1)[0]
        if b != 0:
            ps.append(b)
    em = b"\x00\x02" + bytes(ps) + b"\x00" + msg
    cipher = pow(int.from_bytes(em, "big"), e, n)
    return base64.b64encode(cipher.to_bytes(k, "big")).decode("ascii")


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(float(str(value or "").strip()))
    except (TypeError, ValueError):
        return default


def _safe_xml_fromstring(payload: str) -> ET.Element:
    """Reject DTD/ENTITY declarations before parsing router XML."""
    low = payload.lower()
    if "<!doctype" in low or "<!entity" in low:
        raise AdapterError("XML DTD/entity forbidden")
    try:
        return ET.fromstring(payload)
    except ET.ParseError as exc:
        raise AdapterError(f"XML parse failed: {exc}") from exc


def _para_rows(payload: str) -> list[dict[str, str]]:
    root = _safe_xml_fromstring(payload)
    error = _text(root.findtext(".//IF_ERRORSTR"))
    if error and error.upper() not in SUCCESS_MARKERS:
        raise AdapterError(f"router response error: {error}")
    rows: list[dict[str, str]] = []
    for instance in root.iter():
        if _local_name(instance.tag) != "instance":
            continue
        children = list(instance)
        fields: dict[str, str] = {}
        for index in range(0, len(children) - 1, 2):
            key = _field_name(children[index].text)
            if key:
                fields[key] = _text(children[index + 1].text)
        if fields:
            rows.append(fields)
    return rows


def parse_lan_dhcp(
    group_xml: str,
    relay_xml: str,
    gateway_ip: str,
    static_xml: str = "",
) -> dict[str, Any]:
    groups = _para_rows(group_xml)
    lan: dict[str, str] = {}
    for row in groups:
        if row.get("ipaddress") == gateway_ip:
            lan = row
            break
    if not lan:
        for row in groups:
            if "default" in row.get("name", "").lower():
                lan = row
                break
    if not lan and groups:
        lan = groups[0]
    relays = _para_rows(relay_xml)
    relay = relays[0] if relays else {}
    static_leases: list[dict[str, str]] = []
    if static_xml and static_xml.strip():
        for row in _para_rows(static_xml):
            mac = normalize_mac(
                row.get("macaddr") or row.get("mac") or row.get("macaddress", "")
            )
            ip = normalize_ip(
                row.get("ipaddr") or row.get("ip") or row.get("ipaddress", "")
            )
            name = clean_device_name(row.get("name") or row.get("hostname", ""))
            if mac and ip:
                entry: dict[str, str] = {"mac": mac, "ip": ip}
                if name:
                    entry["name"] = name
                static_leases.append(entry)
    try:
        lease_sec = int(lan.get("leasetime") or 0)
    except ValueError:
        lease_sec = 0
    return {
        "dns1": normalize_ip(lan.get("dnsserver1", "")),
        "dns2": normalize_ip(lan.get("dnsserver2", "")),
        "lease_sec": lease_sec,
        "pool_min": normalize_ip(lan.get("minaddress", "")),
        "pool_max": normalize_ip(lan.get("maxaddress", "")),
        "server_enable": lan.get("enable") in {"1", "true", "yes"},
        "relay_enable": relay.get("dhcprelayenable") in {"1", "true", "yes"},
        "relay_ip": normalize_ip(relay.get("relayip", "")),
        "static_leases": static_leases,
    }


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def _text(value: Any) -> str:
    return " ".join(str(value or "").replace("\x00", "").split())


def _field_name(value: Any) -> str:
    name = re.sub(r"[^a-z0-9]", "", _text(value).lower())
    if name.startswith("luquid"):
        name = name[len("luquid") :]
    return name


def normalize_mac(value: Any) -> str:
    raw = _text(value).lower().replace("-", ":")
    if not MAC_RE.fullmatch(raw):
        return ""
    return raw


def normalize_ip(value: Any) -> str:
    raw = _text(value)
    if not IP_RE.fullmatch(raw):
        return ""
    try:
        octets = [int(part) for part in raw.split(".")]
    except ValueError:
        return ""
    if any(part > 255 for part in octets):
        return ""
    return ".".join(str(part) for part in octets)


def clean_device_name(value: Any) -> str:
    name = _text(value)
    if (
        not name
        or name.lower() in {"?", "(name not found)", "unknown", "unknown device", "n/a", "-"}
        or IP_RE.fullmatch(name)
        or MAC_RE.fullmatch(name)
    ):
        return ""
    return name[:128]


def is_privacy_mac(mac: str) -> bool:
    try:
        return bool(int(mac.split(":", 1)[0], 16) & 0x02)
    except (AttributeError, ValueError, IndexError):
        return False


def _normalize_fields(fields: dict[str, Any], source: str) -> dict[str, Any]:
    out: dict[str, Any] = {"source": source}
    for key, value in fields.items():
        alias = FIELD_ALIASES.get(_field_name(key))
        if not alias:
            continue
        value_text = _text(value)
        if alias == "mac":
            out[alias] = normalize_mac(value_text)
        elif alias == "ip":
            out[alias] = normalize_ip(value_text)
        elif alias == "name" or alias == "label":
            out[alias] = clean_device_name(value_text)
        elif alias == "rssi":
            try:
                out[alias] = int(float(value_text))
            except (TypeError, ValueError):
                continue
        elif alias == "assoc_rate_kbps":
            kbps = _safe_int(value_text, -1)
            if kbps > 0:
                out["link_rate_mbps"] = round(kbps / 1000.0, 1)
        elif alias in {"online_duration_sec", "lease_remaining_sec", "rx_bytes", "tx_bytes", "rx_pkts", "tx_pkts"}:
            num = _safe_int(value_text, -1)
            if num >= 0:
                out[alias] = num
        elif alias == "port":
            if value_text:
                out[alias] = value_text
        elif alias == "active":
            out[alias] = value_text.lower() in {"1", "true", "yes", "on", "connected"}
        else:
            out[alias] = value_text
    if not out.get("name"):
        out.pop("name", None)
    if not out.get("label"):
        out.pop("label", None)
    if not out.get("mac") and not out.get("ip"):
        return {}
    if out.get("label") and not out.get("name"):
        out["name"] = out["label"]
    out.setdefault("network", "unknown")
    return out


def _parse_xml_instances(payload: str, source: str) -> list[dict[str, Any]]:
    root = _safe_xml_fromstring(payload)

    error = _text(root.findtext(".//IF_ERRORSTR"))
    if error and error.upper() not in SUCCESS_MARKERS:
        raise AdapterError(f"router response error: {error}")

    devices: list[dict[str, Any]] = []
    for instance in root.iter():
        if _local_name(instance.tag) != "instance":
            continue
        children = list(instance)
        fields: dict[str, str] = {}
        for index in range(0, len(children) - 1, 2):
            key = _text(children[index].text)
            value = _text(children[index + 1].text)
            if key:
                fields[key] = value
        device = _normalize_fields(fields, source)
        if device:
            devices.append(device)
    return devices


def _walk_json(value: Any, source: str, out: list[dict[str, Any]]) -> None:
    if isinstance(value, dict):
        fields = {
            str(key): item
            for key, item in value.items()
            if _field_name(key) in FIELD_ALIASES
        }
        device = _normalize_fields(fields, source)
        if device:
            out.append(device)
        for item in value.values():
            _walk_json(item, source, out)
    elif isinstance(value, list):
        for item in value:
            _walk_json(item, source, out)


def parse_response(payload: str, source: str) -> list[dict[str, Any]]:
    """Parse ZTE XML pair records or JSON records."""
    if not payload.strip():
        raise AdapterError(f"empty response: {source}")
    if payload.lstrip().startswith("<"):
        return _parse_xml_instances(payload, source)
    try:
        data = json.loads(payload)
    except json.JSONDecodeError as exc:
        raise AdapterError(f"unsupported response: {source}") from exc
    devices: list[dict[str, Any]] = []
    _walk_json(data, source, devices)
    return devices


def merge_devices(devices: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge endpoint duplicates by MAC first, then IP."""
    merged: dict[str, dict[str, Any]] = {}
    for device in devices:
        key = f"mac:{device['mac']}" if device.get("mac") else f"ip:{device['ip']}"
        current = merged.setdefault(key, {})
        for field, value in device.items():
            if value not in ("", None, "unknown"):
                if field == "name" and current.get("name"):
                    continue
                if field == "active" and current.get("active") is True and value is False:
                    continue
                current[field] = value
        current.setdefault("source", device.get("source", "zte"))
    result = []
    for device in merged.values():
        if not device.get("name"):
            device["name"] = ""
        device["privacy_mac"] = is_privacy_mac(device.get("mac", ""))
        device["confidence"] = (
            "high" if device.get("mac") and device.get("ip") and device.get("name")
            else "medium" if device.get("mac")
            else "low"
        )
        device["last_seen"] = datetime.now(timezone.utc).isoformat()
        result.append(device)
    return sorted(result, key=lambda item: (item.get("ip", ""), item.get("mac", "")))


class ZteH3600P:
    """Minimal session client for the H288A-family web interface."""

    def __init__(self, base_url: str, username: str, password: str, timeout: float = 8) -> None:
        self.base_url = base_url.rstrip("/")
        self.username = username
        self.password = password
        self.timeout = timeout
        self.session_token = ""
        self.public_key_pem = ""
        self.logged_in = False
        self.guid = int(time.time() * 1000)
        handlers: list[Any] = [
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPCookieProcessor(CookieJar()),
        ]
        if self.base_url.lower().startswith("https://"):
            ca_file = os.environ.get("MODEM_TLS_CA_FILE", "").strip()
            if ca_file:
                context = ssl.create_default_context(cafile=ca_file)
                # Router ships cert with IP CN but no usable IP SAN; CA file is
                # an explicit local trust anchor, so pin trust and skip hostname.
                context.check_hostname = False
            elif os.environ.get("MODEM_TLS_INSECURE", "false") == "true":
                context = ssl._create_unverified_context()
            else:
                context = ssl.create_default_context()
            handlers.append(urllib.request.HTTPSHandler(context=context))
        self.opener = urllib.request.build_opener(*handlers)

    def _next_guid(self) -> str:
        self.guid += 1
        return str(self.guid)

    def request(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        form: dict[str, Any] | list[tuple[str, Any]] | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> str:
        query = dict(params or {})
        query.setdefault("_", self._next_guid())
        url = f"{self.base_url}{path}"
        encoded = urllib.parse.urlencode(query)
        if encoded:
            url = f"{url}{'&' if '?' in url else '?'}{encoded}"
        data = urllib.parse.urlencode(form).encode() if form is not None else None
        headers = {
            "User-Agent": "Mozilla/5.0 Pi-Gateway modem inventory",
            "Accept": "application/json, text/xml, */*",
            "X-Requested-With": "XMLHttpRequest",
            "Referer": f"{self.base_url}/",
            "Content-Type": "application/x-www-form-urlencoded",
        }
        if extra_headers:
            headers.update(extra_headers)
        request = urllib.request.Request(
            url,
            data=data,
            headers=headers,
            method="POST" if form is not None else "GET",
        )
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                payload = response.read(2_000_000).decode("utf-8", "replace")
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise AdapterError(f"router request failed: {exc}") from exc
        if _is_session_timeout(payload):
            raise AdapterError("router session expired")
        return payload

    def open_view(self, view_tag: str) -> tuple[str, str]:
        html = self.request("/", params={"_type": "menuView", "_tag": view_tag})
        token = _page_session_token(html) or self.session_token
        if token:
            self.session_token = token
        return html, token

    def menu_data(
        self,
        tag: str,
        token: str,
        *,
        extra_params: dict[str, Any] | None = None,
    ) -> str:
        params: dict[str, Any] = {"_type": "menuData", "_tag": tag, "_sessionTOKEN": token}
        if extra_params:
            params.update(extra_params)
        return self.request("/", params=params)

    def signed_post(
        self,
        tag: str,
        fields: list[tuple[str, str]],
        *,
        view_tag: str,
        extra_params: dict[str, Any] | None = None,
    ) -> str:
        if not self.public_key_pem:
            home = self.request("/")
            self.public_key_pem = _extract_public_key_pem(home)
        if not self.public_key_pem:
            raise AdapterError("router RSA public key unavailable")
        _, token = self.open_view(view_tag)
        if not token:
            raise AdapterError(f"session token unavailable for {view_tag}")
        body_pairs = list(fields) + [("_sessionTOKEN", token)]
        body = urllib.parse.urlencode(body_pairs)
        digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
        check_hdr = _rsa_pkcs1v15_encrypt_b64(self.public_key_pem, digest)
        params: dict[str, Any] = {"_type": "menuData", "_tag": tag}
        if extra_params:
            params.update(extra_params)
        xml = self.request("/", params=params, form=body_pairs, extra_headers={"Check": check_hdr})
        _para_rows(xml)
        return xml

    def login(self) -> None:
        try:
            session_payload = json.loads(
                self.request(
                    "/",
                    params={"_type": "loginData", "_tag": "login_entry"},
                )
            )
        except (json.JSONDecodeError, AdapterError) as exc:
            raise AdapterError(f"session token unavailable: {exc}") from exc
        if int(session_payload.get("lockingTime") or 0) != 0:
            raise AdapterError("router login is locked")
        session_token = _text(session_payload.get("sess_token"))
        if not session_token:
            raise AdapterError("router session token empty")

        token_payload = self.request(
            "/",
            params={"_type": "loginData", "_tag": "login_token"},
        )
        try:
            token_root = _safe_xml_fromstring(token_payload)
        except AdapterError as exc:
            raise AdapterError(f"login token XML invalid: {exc}") from exc
        login_token = _text(token_root.text)
        if _local_name(token_root.tag) != "ajax_response_xml_root" or not login_token:
            raise AdapterError("login token empty or unexpected")

        password_hash = hashlib.sha256(
            f"{self.password}{login_token}".encode("utf-8")
        ).hexdigest()
        try:
            result = json.loads(
                self.request(
                    "/",
                    params={"_type": "loginData", "_tag": "login_entry"},
                    form={
                        "action": "login",
                        "Password": password_hash,
                        "Username": self.username,
                        "_sessionTOKEN": session_token,
                    },
                )
            )
        except (json.JSONDecodeError, AdapterError) as exc:
            raise AdapterError(f"login response invalid: {exc}") from exc
        # ZTE panel JS: login_need_refresh=true → reload (success); false → DisplayLoginErrorTip.
        if result.get("login_need_refresh") in (True, 1, "1"):
            self.session_token = _text(result.get("sess_token")) or session_token
            self.logged_in = True
            try:
                home = self.request("/")
                self.public_key_pem = _extract_public_key_pem(home)
            except AdapterError:
                pass
            return
        if result.get("lockingTime") not in (None, 0, "0"):
            raise AdapterError("router login rejected or locked")
        message = _text(result.get("loginErrMsg")) or "router login rejected"
        raise AdapterError(message)

    def logout(self) -> None:
        if not self.logged_in:
            return
        self.logged_in = False
        try:
            self.request(
                "/",
                params={"_type": "loginData", "_tag": "logout_entry"},
                form={"IF_LogOff": "1", "_sessionTOKEN": self.session_token},
            )
        except AdapterError:
            pass

    def fetch_telemetry(self) -> dict[str, Any]:
        """Collect read-only router system, WAN, LAN port, Wi-Fi, security & DHCP lease telemetry."""
        telemetry: dict[str, Any] = {}

        # 1. System info (CPU, RAM, uptime, model, firmware)
        try:
            _, tok = self.open_view("statusMgr")
            sys_info: dict[str, Any] = {}
            for row in _para_rows(self.menu_data("SystemInfo_lua.lua", tok)):
                if "cpuusage" in row:
                    sys_info["cpu_pct"] = _safe_int(row["cpuusage"], -1)
                if "memoryusage" in row:
                    sys_info["mem_pct"] = _safe_int(row["memoryusage"], -1)
                if "uptime" in row:
                    sys_info["uptime_sec"] = _safe_int(row["uptime"], -1)
            for row in _para_rows(self.menu_data("devmgr_statusmgr_lua.lua", tok)):
                for src, dst in (
                    ("modelname", "model"),
                    ("hardwarever", "hardware_ver"),
                    ("softwarever", "software_ver"),
                ):
                    if row.get(src):
                        sys_info[dst] = row[src]
            if sys_info:
                telemetry["system"] = sys_info
        except AdapterError:
            pass

        # 2. WAN interface & PPPoE INTERNET status (public IP & credentials intentionally omitted)
        try:
            _, tok = self.open_view("ethWanStatus")
            wan: dict[str, Any] = {}
            eth_rows = _para_rows(self.menu_data("eth_interface_status_lua.lua", tok))
            if eth_rows:
                r = eth_rows[0]
                wan.update({
                    "eth_status": r.get("status", ""),
                    "eth_speed_mbps": _safe_int(r.get("linkspeed"), 0),
                    "eth_duplex": r.get("linkduplex", ""),
                    "eth_rx_bytes": _safe_int(r.get("bytesreceived"), 0),
                    "eth_tx_bytes": _safe_int(r.get("bytessent"), 0),
                    "eth_rx_pkts": _safe_int(r.get("packetsreceived"), 0),
                    "eth_tx_pkts": _safe_int(r.get("packetssent"), 0),
                })
            try:
                inet_xml = self.menu_data(
                    "wan_internet_lua.lua",
                    tok,
                    extra_params={"TypeUplink": "2", "pageType": "1"},
                )
                for r in _para_rows(inet_xml):
                    if str(r.get("wancname") or "").upper() == "INTERNET" or r.get("strservlist") == "INTERNET":
                        wan.update({
                            "conn_status": r.get("connstatus", ""),
                            "conn_status6": r.get("connstatus6", ""),
                            "wantype": r.get("wantype", ""),
                            "ip_mode": r.get("ipmode", ""),
                            "uptime_sec": _safe_int(r.get("uptime"), 0),
                            "mtu": _safe_int(r.get("mtu"), 0),
                            "vlan_id": _safe_int(r.get("vlanid"), 0),
                            "isp_dns1": normalize_ip(r.get("dns1", "")),
                            "isp_dns2": normalize_ip(r.get("dns2", "")),
                            "firewall_enable": r.get("firewallenable") in {"1", "true", "yes"},
                        })
                        break
            except AdapterError:
                pass
            if wan:
                telemetry["wan"] = wan
        except AdapterError:
            pass

        # 3. LAN Ethernet ports
        try:
            _, tok = self.open_view("LANStatusBar")
            lan_ports: list[dict[str, Any]] = []
            for r in _para_rows(self.menu_data("eth_lanstatus_lua.lua", tok)):
                alias = r.get("aliasname", "")
                if not alias.upper().startswith("LAN"):
                    continue
                lan_ports.append({
                    "port": alias,
                    "status": r.get("status", ""),
                    "speed_mbps": _safe_int(r.get("linkspeed"), 0),
                    "duplex": r.get("linkduplex", ""),
                    "rx_bytes": _safe_int(r.get("bytesreceived"), 0),
                    "tx_bytes": _safe_int(r.get("bytessent"), 0),
                })
            if lan_ports:
                telemetry["lan_ports"] = lan_ports
        except AdapterError:
            pass

        # 4. Wi-Fi radios, channels, SSIDs, traffic (passphrases/keys never collected)
        try:
            _, tok = self.open_view("WLANStatusBar")
            wifi_rows = _para_rows(self.menu_data("wlan_status_lua.lua", tok))
            rd_bands: dict[str, str] = {}
            ssids_by_id: dict[str, dict[str, Any]] = {}
            for r in wifi_rows:
                iid = r.get("instid", "")
                if iid.startswith("DEV.WIFI.RD") and r.get("band"):
                    rd_bands[iid] = r["band"]
                elif iid.startswith("DEV.WIFI.AP"):
                    rec = ssids_by_id.setdefault(iid, {"instid": iid})
                    if "alias" in r:
                        rec["alias"] = r["alias"]
                    if "essid" in r:
                        rec["ssid"] = r["essid"]
                    if "enable" in r:
                        rec["enabled"] = r["enable"] in {"1", "true", "yes"}
                    if r.get("wlanviewname"):
                        rec["radio"] = r["wlanviewname"]
                    if r.get("channelinused"):
                        rec["channel"] = _safe_int(r["channelinused"], 0)
                    if r.get("bandwidthinused"):
                        rec["bandwidth"] = r["bandwidthinused"]
                    if "totalbytessent" in r:
                        rec["tx_bytes"] = _safe_int(r["totalbytessent"], 0)
                    if "totalbytesreceived" in r:
                        rec["rx_bytes"] = _safe_int(r["totalbytesreceived"], 0)
            radios_by_id: dict[str, dict[str, Any]] = {
                rid: {"id": rid, "band": band} for rid, band in rd_bands.items()
            }
            try:
                _, wtok = self.open_view("wlanBasic")
                for r in _para_rows(self.menu_data("wlan_basiconoff_lua.lua", wtok)):
                    rid = r.get("instid", "")
                    if rid.startswith("DEV.WIFI.RD"):
                        rec = radios_by_id.setdefault(rid, {"id": rid, "band": r.get("band", "")})
                        rec["enabled"] = r.get("radiostatus") in {"1", "true", "yes"}
                for r in _para_rows(self.menu_data("wlan_basicadconf_lua.lua", wtok)):
                    rid = r.get("instid", "")
                    if rid.startswith("DEV.WIFI.RD"):
                        rec = radios_by_id.setdefault(rid, {"id": rid, "band": r.get("band", "")})
                        if r.get("band"):
                            rec["band"] = r["band"]
                        if r.get("channel"):
                            rec["channel"] = _safe_int(r["channel"], 0)
                        if r.get("bandwidth"):
                            rec["bandwidth"] = r["bandwidth"]
                        if r.get("cardmode"):
                            rec["mode"] = r["cardmode"]
                        rec["auto_channel"] = r.get("autochannelenabled") in {"1", "true", "yes"}
            except AdapterError:
                pass
            band_steering: bool | None = None
            try:
                _, btok = self.open_view("wlanbandsteer")
                bs_rows = _para_rows(self.menu_data("wlan_band_steering_lua.lua", btok))
                if bs_rows and "bandsteering" in bs_rows[0]:
                    band_steering = bs_rows[0]["bandsteering"] in {"1", "true", "yes"}
            except AdapterError:
                pass
            ssids: list[dict[str, Any]] = []
            for rec in ssids_by_id.values():
                rid = rec.get("radio", "")
                if rid and rid in radios_by_id:
                    rec["band"] = radios_by_id[rid].get("band", "")
                ssids.append(rec)
            telemetry["wifi"] = {
                "band_steering": band_steering,
                "radios": sorted(radios_by_id.values(), key=lambda x: x.get("id", "")),
                "ssids": sorted(ssids, key=lambda x: x.get("instid", "")),
            }
        except AdapterError:
            pass

        # 5. Security & UPnP summary
        security: dict[str, Any] = {}
        try:
            _, tok = self.open_view("firewall")
            for r in _para_rows(self.menu_data("firewall_config_lua.lua", tok)):
                if "quickwanfirewall" in r:
                    security["wan_firewall"] = r["quickwanfirewall"] in {"1", "true", "yes"}
                if "antiattack" in r:
                    security["anti_attack"] = r["antiattack"] in {"1", "true", "yes"}
        except AdapterError:
            pass
        try:
            _, tok = self.open_view("upnp")
            security["upnp_mappings"] = len(_para_rows(self.menu_data("upnp_portmapping_lua.lua", tok)))
        except AdapterError:
            pass
        try:
            _, tok = self.open_view("wlanAdvanced")
            policies = {}
            for r in _para_rows(self.menu_data("wlan_macfilteraclpolicy_lua.lua", tok)):
                if r.get("alias") and r.get("aclpolicy"):
                    policies[r["alias"]] = r["aclpolicy"]
            if policies:
                security["mac_filter_policies"] = policies
        except AdapterError:
            pass
        if security:
            telemetry["security"] = security

        # 6. Modem LocalDNS upstream forwarder (guards ZTE hidden secondary .1 / fe80::1 DNS)
        try:
            _, tok = self.open_view("dns")
            rows = _para_rows(self.menu_data("dns_localdns_lua.lua", tok))
            if rows:
                r = rows[0]
                telemetry["local_dns"] = {
                    "dns1": normalize_ip(r.get("seripaddress1", "")) or r.get("seripaddress1", ""),
                    "dns2": normalize_ip(r.get("seripaddress2", "")) or r.get("seripaddress2", ""),
                    "domain": str(r.get("domainname") or "local"),
                }
        except AdapterError:
            pass

        return telemetry

    def fetch_devices(
        self,
        wifi_info: dict[str, Any] | None = None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str]:
        """Collect active Wi-Fi + LAN devices (with RSSI, band, rate, traffic), DHCP leases, and fresh lanMgrIpv4 token."""
        ssid_band: dict[str, str] = {}
        for ssid in (wifi_info or {}).get("ssids") or []:
            alias = str(ssid.get("alias") or "").strip()
            band = str(ssid.get("band") or "").strip()
            if alias and band:
                ssid_band[alias] = band
        # Fallback ZTE H3600P convention if WLANStatusBar was skipped
        for n in range(1, 5):
            ssid_band.setdefault(f"SSID{n}", "2.4GHz")
        for n in range(5, 9):
            ssid_band.setdefault(f"SSID{n}", "5GHz")

        raw: list[dict[str, Any]] = []
        expired = False
        wifi_ok = False
        wifi_complete = False
        wifi_reason = ""
        lan_ok = False
        lan_complete = False
        lan_reason = ""

        # 1. Active Wi-Fi clients with RSSI, link rate (Mbps), online duration & RX/TX counters
        try:
            _, tok = self.open_view("SSIDDevBar")
            for tag in ("accessdev_ssiddev_lua.lua", "wlanclient_state_count_lua.lua"):
                try:
                    payload = self.menu_data(tag, tok)
                    for item in parse_response(payload, f"{tag}:WLAN"):
                        item["network"] = "WLAN"
                        item.setdefault("active", True)
                        port = str(item.get("port") or "")
                        if port in ssid_band and not item.get("band"):
                            item["band"] = ssid_band[port]
                        raw.append(item)
                    wifi_ok = True
                    if tag == "accessdev_ssiddev_lua.lua":
                        wifi_complete = True
                except AdapterError as exc:
                    if tag == "accessdev_ssiddev_lua.lua":
                        wifi_reason = str(exc)
                    if str(exc) == "router session expired":
                        expired = True
        except AdapterError as exc:
            wifi_reason = str(exc)
            if str(exc) == "router session expired":
                expired = True

        # 2. Active wired LAN clients with physical port & online duration
        try:
            _, tok = self.open_view("LANDevsBar")
            payload = self.menu_data("accessdev_landevs_lua.lua", tok)
            for item in parse_response(payload, "accessdev_landevs_lua.lua:LAN"):
                item["network"] = "LAN"
                item.setdefault("active", True)
                raw.append(item)
            lan_ok = True
            lan_complete = True
        except AdapterError as exc:
            lan_reason = str(exc)
            if str(exc) == "router session expired":
                expired = True

        # 3. Fallback hiddenData endpoints only if SSIDDevBar or LANDevsBar failed
        if not (wifi_complete and lan_complete):
            for tag, extra_params, network in (
                ("accessdev_data", {"DeveiceType": "ALL"}, "ALL"),
                ("accessdev_data", {"DeveiceType": "WLAN"}, "WLAN"),
            ):
                try:
                    payload = self.request("/", params={"_type": "hiddenData", "_tag": tag, **extra_params})
                    parsed_fb = parse_response(payload, f"{tag}:{network}")
                    for item in parsed_fb:
                        if network == "WLAN":
                            item["network"] = "WLAN"
                        item.setdefault("active", True)
                        raw.append(item)
                    if network == "WLAN" and parsed_fb:
                        wifi_ok = True
                        wifi_complete = True
                        wifi_reason = ""
                    elif network == "ALL" and parsed_fb:
                        lan_ok = True
                        lan_complete = True
                        lan_reason = ""
                except AdapterError as exc:
                    if str(exc) == "router session expired":
                        expired = True

        # 4. Open lanMgrIpv4 LAST so its session token stays valid for fetch_lan_dhcp() right after
        dhcp_leases: list[dict[str, Any]] = []
        lease_by_mac: dict[str, dict[str, Any]] = {}
        lan_token = ""
        leases_ok = False
        leases_reason = ""
        try:
            _, lan_token = self.open_view("lanMgrIpv4")
            for row in _para_rows(self.menu_data("Localnet_Lan_Clinet_lua.lua", lan_token)):
                mac = normalize_mac(row.get("macaddr") or row.get("mac") or "")
                ip = normalize_ip(row.get("ipaddr") or row.get("ip") or "")
                if not mac:
                    continue
                lease = {
                    "mac": mac,
                    "ip": ip,
                    "name": clean_device_name(row.get("hostname") or row.get("name") or ""),
                    "port": _text(row.get("phyportname")),
                    "lease_remaining_sec": _safe_int(row.get("expiredtime"), 0),
                }
                dhcp_leases.append(lease)
                lease_by_mac[mac] = lease
            leases_ok = True
        except AdapterError as exc:
            lan_token = ""
            leases_reason = str(exc)

        self.last_collection = {
            "wifi": {"ok": wifi_ok, "complete": wifi_complete, "reason": wifi_reason},
            "lan": {"ok": lan_ok, "complete": lan_complete, "reason": lan_reason},
            "dhcp_leases": {"ok": leases_ok, "complete": leases_ok, "reason": leases_reason},
            "all_clients_complete": bool(wifi_complete and lan_complete),
        }

        devices = merge_devices(raw)
        for dev in devices:
            lease = lease_by_mac.get(dev.get("mac", ""))
            if lease:
                if not dev.get("name") and lease.get("name"):
                    dev["name"] = lease["name"]
                    dev["confidence"] = "high" if dev.get("mac") and dev.get("ip") else dev.get("confidence", "medium")
                if lease.get("lease_remaining_sec"):
                    dev["lease_remaining_sec"] = lease["lease_remaining_sec"]
                if not dev.get("port") and lease.get("port"):
                    dev["port"] = lease["port"]
                    if lease["port"] in ssid_band and not dev.get("band"):
                        dev["band"] = ssid_band[lease["port"]]
        if not devices and not (wifi_complete and lan_complete):
            if expired:
                raise AdapterError("router session expired")
            raise AdapterError("no valid device records in router responses")
        return devices, dhcp_leases, lan_token

    def fetch_lan_dhcp(self, *, lan_token: str = "") -> dict[str, Any]:
        token = lan_token or self.open_view("lanMgrIpv4")[1]
        if not token:
            raise AdapterError("lan dhcp session token empty")
        group_xml = self.menu_data("Localnet_Lan_group_lua.lua", token)
        relay_xml = self.menu_data("Localnet_Lan_dhcp_enable_lua.lua", token)
        static_xml = ""
        try:
            static_xml = self.menu_data("Localnet_LanMgrIpv4_DHCPStaticRule_lua.lua", token)
        except AdapterError:
            static_xml = ""
        gateway_ip = os.environ.get("LAN_GATEWAY") or os.environ.get("MODEM_GATEWAY") or "192.168.1.1"
        return parse_lan_dhcp(group_xml, relay_xml, gateway_ip, static_xml=static_xml)

    def ping_diagnostic(self, host: str, *, interface: str = "DEV.IP.IF1", wait_sec: float = 6.0) -> dict[str, Any]:
        host = host.strip()
        if not host or not (normalize_ip(host) or HOST_RE.fullmatch(host)):
            raise AdapterError("invalid diagnostic host")
        self.signed_post(
            "networkdiag_ping_lua.lua",
            [
                ("IF_ACTION", "PingDiagnosis"),
                ("_InstID", ""),
                ("Host", host),
                ("Interface", interface),
                ("IPVersion", "IPv4"),
            ],
            view_tag="networkDiag",
        )
        deadline = time.monotonic() + max(1.0, wait_sec)
        last: dict[str, str] = {}
        while time.monotonic() < deadline:
            time.sleep(1.0)
            _, tok = self.open_view("networkDiag")
            rows = _para_rows(self.menu_data("networkdiag_ping_lua.lua", tok))
            if rows:
                last = rows[0]
                if last.get("diagnosticsstate", "").lower() not in {"", "requested", "none"}:
                    break
        return {
            "host": host,
            "state": last.get("diagnosticsstate", "Unknown"),
            "result": last.get("pingack") or last.get("pingresult") or "",
        }

    def add_dhcp_reservation(
        self,
        mac: str,
        ip: str,
        name: str,
        *,
        lan_subnet: str = "",
        gateway_ip: str = "",
        pi_ip: str = "",
    ) -> dict[str, str]:
        norm_mac = normalize_mac(mac)
        norm_ip = normalize_ip(ip)
        clean_name = re.sub(r"[^A-Za-z0-9._-]", "", name.strip())[:32]
        if not norm_mac or not norm_ip or not clean_name:
            raise AdapterError("valid MAC, IPv4, and alphanumeric name are required")
        addr = ipaddress.IPv4Address(norm_ip)
        if not addr.is_private:
            raise AdapterError("reservation IP must be a private LAN IPv4 address")
        subnet_raw = lan_subnet or os.environ.get("LAN_SUBNET_CIDR", "")
        if subnet_raw:
            try:
                net = ipaddress.IPv4Network(subnet_raw, strict=False)
            except ValueError as exc:
                raise AdapterError(f"invalid LAN_SUBNET_CIDR: {subnet_raw}") from exc
            if addr not in net or addr in {net.network_address, net.broadcast_address}:
                raise AdapterError(f"reservation IP {norm_ip} is outside LAN subnet {net}")
        gw = normalize_ip(gateway_ip or os.environ.get("LAN_GATEWAY", ""))
        pi = normalize_ip(pi_ip or os.environ.get("PI_STATIC_IP", ""))
        if norm_ip in {x for x in (gw, pi) if x}:
            raise AdapterError(f"refusing to reserve infrastructure IP {norm_ip}")

        _, tok = self.open_view("lanMgrIpv4")
        existing_rows = _para_rows(self.menu_data("Localnet_LanMgrIpv4_DHCPStaticRule_lua.lua", tok))
        for r in existing_rows:
            r_mac = normalize_mac(r.get("macaddr") or r.get("mac") or "")
            r_ip = normalize_ip(r.get("ipaddr") or r.get("ip") or "")
            if r_mac == norm_mac and r_ip == norm_ip:
                return {"mac": norm_mac, "ip": norm_ip, "name": clean_name, "verification": "already_exists"}
            if r_ip == norm_ip and r_mac != norm_mac:
                raise AdapterError(f"IP {norm_ip} is already reserved for {r_mac}")
            if r_mac == norm_mac and r_ip != norm_ip:
                raise AdapterError(f"MAC {norm_mac} already has reservation {r_ip}; delete it first")

        self.signed_post(
            "Localnet_LanMgrIpv4_DHCPStaticRule_lua.lua",
            [
                ("IF_ACTION", "Apply"),
                ("_InstID", "-1"),
                ("HostCfgViewName", "IGD.LD1.HostCfg"),
                ("Name", clean_name),
                ("MACAddr", norm_mac),
                ("IPAddr", norm_ip),
            ],
            view_tag="lanMgrIpv4",
        )
        verification = "uncertain"
        try:
            _, vtok = self.open_view("lanMgrIpv4")
            verify_rows = _para_rows(self.menu_data("Localnet_LanMgrIpv4_DHCPStaticRule_lua.lua", vtok))
            if any(
                normalize_mac(r.get("macaddr") or r.get("mac") or "") == norm_mac
                and normalize_ip(r.get("ipaddr") or r.get("ip") or "") == norm_ip
                for r in verify_rows
            ):
                verification = "verified"
        except AdapterError:
            verification = "uncertain"
        return {"mac": norm_mac, "ip": norm_ip, "name": clean_name, "verification": verification}

    def delete_dhcp_reservation(self, mac: str, *, protect_ip: str = "") -> dict[str, str]:
        norm_mac = normalize_mac(mac)
        if not norm_mac:
            raise AdapterError("valid MAC address is required")
        _, tok = self.open_view("lanMgrIpv4")
        rows = _para_rows(self.menu_data("Localnet_LanMgrIpv4_DHCPStaticRule_lua.lua", tok))
        target: dict[str, str] | None = None
        for r in rows:
            if normalize_mac(r.get("macaddr") or r.get("mac") or "") == norm_mac:
                target = r
                break
        if not target or not target.get("instid"):
            raise AdapterError(f"no DHCP reservation found for {norm_mac}")
        if protect_ip and normalize_ip(target.get("ipaddr", "")) == normalize_ip(protect_ip):
            raise AdapterError("refusing to delete Pi static DHCP reservation")
        self.signed_post(
            "Localnet_LanMgrIpv4_DHCPStaticRule_lua.lua",
            [
                ("IF_ACTION", "Delete"),
                ("_InstID", target["instid"]),
            ],
            view_tag="lanMgrIpv4",
        )
        verification = "uncertain"
        try:
            _, vtok = self.open_view("lanMgrIpv4")
            after_rows = _para_rows(self.menu_data("Localnet_LanMgrIpv4_DHCPStaticRule_lua.lua", vtok))
            if not any(normalize_mac(r.get("macaddr") or r.get("mac") or "") == norm_mac for r in after_rows):
                verification = "verified"
        except AdapterError:
            verification = "uncertain"
        return {
            "mac": norm_mac,
            "ip": target.get("ipaddr", ""),
            "instid": target["instid"],
            "verification": verification,
        }

    def set_guest_wifi(self, enable: bool) -> list[dict[str, Any]]:
        _, tok = self.open_view("wlanBasic")
        rows = _para_rows(self.menu_data("wlan_sssidconf_encryoption_lua.lua", tok))
        primary_ids = {"DEV.WIFI.AP1", "DEV.WIFI.AP5"}
        targets = [
            r for r in rows
            if r.get("instid") not in primary_ids
            and (
                r.get("instid") in {"DEV.WIFI.AP4", "DEV.WIFI.AP8"}
                or str(r.get("essid") or "").lower().startswith(("misafir", "guest"))
            )
        ]
        if not targets:
            raise AdapterError("no guest Wi-Fi SSID instances found")
        updated: list[dict[str, Any]] = []
        flag = "1" if enable else "0"
        for r in targets:
            iid = r["instid"]
            try:
                self.signed_post(
                    "wlan_sssidconf_encryoption_lua.lua",
                    [
                        ("IF_ACTION", "Apply"),
                        ("_InstID", iid),
                        ("Enable", flag),
                        ("ESSID", r.get("essid") or r.get("alias") or iid),
                        ("ESSIDHideEnable", r.get("essidhideenable", "0")),
                    ],
                    view_tag="wlanBasic",
                )
                updated.append({"instid": iid, "ssid": r.get("essid", ""), "enabled": enable, "applied": True, "verification": "uncertain"})
            except AdapterError as exc:
                updated.append({"instid": iid, "ssid": r.get("essid", ""), "enabled": enable, "applied": False, "verification": "failed", "error": str(exc)})
        if not any(item["applied"] for item in updated):
            raise AdapterError("guest Wi-Fi apply failed on all guest SSIDs")
        try:
            _, vtok = self.open_view("wlanBasic")
            verify_map = {
                r.get("instid", ""): r.get("enable", "")
                for r in _para_rows(self.menu_data("wlan_sssidconf_encryoption_lua.lua", vtok))
            }
            for item in updated:
                if not item["applied"]:
                    continue
                actual = verify_map.get(item["instid"])
                if actual in {"0", "1"}:
                    item["verification"] = "verified" if actual == flag else "mismatch"
        except AdapterError:
            pass
        return updated

    def set_local_dns(
        self, dns1: str, dns2: str = "0.0.0.0", *, domain: str = "local"
    ) -> dict[str, str]:
        """Set ZTE LocalDNS upstream resolvers (reject private LAN IPs to avoid NXDOMAIN stalls)."""
        clean_dns1 = "0.0.0.0" if dns1.strip() in {"", "0.0.0.0"} else normalize_ip(dns1)
        clean_dns2 = "0.0.0.0" if dns2.strip() in {"", "0.0.0.0"} else normalize_ip(dns2)
        if not clean_dns1 or not clean_dns2:
            raise AdapterError("valid IPv4 addresses (or 0.0.0.0) required for local-dns")
        for label, ip_str in (("dns1", clean_dns1), ("dns2", clean_dns2)):
            if ip_str != "0.0.0.0":
                addr = ipaddress.IPv4Address(ip_str)
                if addr.is_private or addr.is_loopback or addr.is_link_local or addr.is_multicast:
                    raise AdapterError(f"{label} ({ip_str}) must be a public IPv4 resolver")
        clean_domain = re.sub(r"[^A-Za-z0-9.-]", "", domain.strip())[:64] or "local"
        self.signed_post(
            "dns_localdns_lua.lua",
            [
                ("IF_ACTION", "Apply"),
                ("_InstID", "IGD"),
                ("DomainName", clean_domain),
                ("SerIPAddress1", clean_dns1),
                ("SerIPAddress2", clean_dns2),
            ],
            view_tag="dns",
        )
        verification = "uncertain"
        try:
            _, vtok = self.open_view("dns")
            rows = _para_rows(self.menu_data("dns_localdns_lua.lua", vtok))
            if rows:
                r = rows[0]
                if r.get("seripaddress1") == clean_dns1 and r.get("seripaddress2") == clean_dns2:
                    verification = "verified"
                else:
                    verification = "mismatch"
        except AdapterError:
            pass
        return {
            "dns1": clean_dns1,
            "dns2": clean_dns2,
            "domain": clean_domain,
            "verification": verification,
        }

    def reboot(self) -> None:
        self.signed_post(
            "devmgr_restartmgr_lua.lua",
            [("IF_ACTION", "Restart")],
            view_tag="rebootAndReset",
        )


def write_snapshot(
    path: str,
    base_url: str,
    devices: list[dict[str, Any]],
    lan_dhcp: dict[str, Any] | None = None,
    telemetry: dict[str, Any] | None = None,
    dhcp_leases: list[dict[str, Any]] | None = None,
    collection: dict[str, Any] | None = None,
) -> None:
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    snapshot: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "source": "zte-h3600p",
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "router": {"url": base_url},
        "devices": devices,
    }
    if lan_dhcp:
        snapshot["lan_dhcp"] = lan_dhcp
    if telemetry:
        for key in ("system", "wan", "lan_ports", "wifi", "security", "local_dns"):
            if telemetry.get(key):
                snapshot[key] = telemetry[key]
    if dhcp_leases:
        snapshot["dhcp_leases"] = dhcp_leases
    if collection:
        snapshot["collection"] = collection
    fd, temp_path = tempfile.mkstemp(
        prefix=f".{destination.name}.", suffix=".tmp", dir=destination.parent
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(snapshot, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.chmod(temp_path, 0o640)
        if os.geteuid() == 0:
            pstat = destination.parent.stat()
            os.chown(temp_path, pstat.st_uid, pstat.st_gid)
        os.replace(temp_path, destination)
    finally:
        try:
            os.unlink(temp_path)
        except FileNotFoundError:
            pass


def self_check() -> None:
    xml = """
    <ajax_response_xml_root>
      <IF_ERRORSTR>SUCC</IF_ERRORSTR>
      <OBJ_ACCESSDEV_ID><Instance>
        <P>HostName</P><V>M2003J15SC</V>
        <P>IPAddress</P><V>192.0.2.10</V>
        <P>MACAddress</P><V>AA-BB-CC-DD-EE-01</V>
        <P>Active</P><V>1</V>
      </Instance></OBJ_ACCESSDEV_ID>
    </ajax_response_xml_root>
    """
    parsed = parse_response(xml, "fixture")
    assert parsed[0]["name"] == "M2003J15SC"
    assert parsed[0]["mac"] == "aa:bb:cc:dd:ee:01"
    assert parsed[0]["ip"] == "192.0.2.10"
    ssid_xml = """
    <ajax_response_xml_root>
      <IF_ERRORSTR>SUCC</IF_ERRORSTR>
      <OBJ_WLAN_AD_ID><Instance>
        <ParaName>RSSI</ParaName><ParaValue>-68</ParaValue>
        <ParaName>AssocRate</ParaName><ParaValue>1201000</ParaValue>
        <ParaName>ADMACAddress</ParaName><ParaValue>AA-BB-CC-DD-EE-01</ParaValue>
      </Instance></OBJ_WLAN_AD_ID>
    </ajax_response_xml_root>
    """
    ssid_parsed = parse_response(ssid_xml, "accessdev_ssiddev_lua.lua:WLAN")
    assert ssid_parsed[0]["rssi"] == -68 and ssid_parsed[0]["link_rate_mbps"] == 1201.0
    liquid = """
    <ajax_response_xml_root>
      <IF_ERRORSTR>SUCC</IF_ERRORSTR>
      <OBJ_ACCESSDEV_ID><Instance>
        <ParaName>_LuQUID_MACAddress</ParaName><ParaValue>AA-BB-CC-DD-EE-02</ParaValue>
        <ParaName>_LuQUID_HostName</ParaName><ParaValue>iPhone</ParaValue>
        <ParaName>_LuQUID_IPAddress</ParaName><ParaValue>192.0.2.20</ParaValue>
      </Instance></OBJ_ACCESSDEV_ID>
    </ajax_response_xml_root>
    """
    liquid_parsed = parse_response(liquid, "hiddenData")
    assert liquid_parsed[0]["name"] == "iPhone"
    assert liquid_parsed[0]["mac"] == "aa:bb:cc:dd:ee:02"
    merged = merge_devices(parsed + ssid_parsed + [{"mac": parsed[0]["mac"], "ip": "", "name": "M2003J15SC", "source": "topology"}])
    assert len(merged) == 1 and merged[0]["rssi"] == -68 and merged[0]["link_rate_mbps"] == 1201.0
    assert "last_seen" in merged[0]
    assert "source" in merged[0]
    assert merged[0]["privacy_mac"] is True
    assert merged[0]["confidence"] == "high"
    assert hashlib.sha256(b"secret-token").hexdigest()
    assert _is_session_timeout(
        "<ajax_response_xml_root><IF_ERRORSTR>SessionTimeout</IF_ERRORSTR></ajax_response_xml_root>"
    )
    assert _is_session_timeout(
        '<?xml version="1.0"?><ajax_response_xml_root><IF_ERRORSTR>Session Timeout</IF_ERRORSTR></ajax_response_xml_root>'
    )
    assert not _is_session_timeout(
        '<html><script>if (get("IF_ERRORSTR") === "SessionTimeout") reload();</script></html>'
    )
    assert not _is_session_timeout(
        "<ajax_response_xml_root><IF_ERRORSTR>SUCC</IF_ERRORSTR><Value>SessionTimeout</Value></ajax_response_xml_root>"
    )
    group_xml = """
    <ajax_response_xml_root><IF_ERRORSTR>SUCC</IF_ERRORSTR>
      <OBJ_LANGROUP_ID><Instance>
        <ParaName>IPAddress</ParaName><ParaValue>192.0.2.1</ParaValue>
        <ParaName>DNSServer1</ParaName><ParaValue>192.0.2.10</ParaValue>
        <ParaName>DNSServer2</ParaName><ParaValue>0.0.0.0</ParaValue>
        <ParaName>Name</ParaName><ParaValue>Default Group</ParaValue>
        <ParaName>MinAddress</ParaName><ParaValue>192.0.2.100</ParaValue>
        <ParaName>MaxAddress</ParaName><ParaValue>192.0.2.200</ParaValue>
        <ParaName>LeaseTime</ParaName><ParaValue>3600</ParaValue>
        <ParaName>Enable</ParaName><ParaValue>1</ParaValue>
      </Instance></OBJ_LANGROUP_ID>
    </ajax_response_xml_root>
    """
    relay_xml = """
    <ajax_response_xml_root><IF_ERRORSTR>SUCC</IF_ERRORSTR>
      <OBJ_DHCPRELAY_ID><Instance>
        <ParaName>DHCPRelayEnable</ParaName><ParaValue>0</ParaValue>
        <ParaName>RelayIP</ParaName><ParaValue>192.0.2.10</ParaValue>
      </Instance></OBJ_DHCPRELAY_ID>
    </ajax_response_xml_root>
    """
    lan = parse_lan_dhcp(group_xml, relay_xml, "192.0.2.1")
    assert lan["dns1"] == "192.0.2.10"
    assert lan["dns2"] == "0.0.0.0"
    assert lan["relay_enable"] is False
    assert lan["lease_sec"] == 3600
    assert lan["static_leases"] == []
    static_xml = """
    <ajax_response_xml_root><IF_ERRORSTR>SUCC</IF_ERRORSTR>
      <OBJ_DHCPBIND_ID><Instance>
        <ParaName>Name</ParaName><ParaValue>pi</ParaValue>
        <ParaName>MACAddr</ParaName><ParaValue>AA-BB-CC-DD-EE-50</ParaValue>
        <ParaName>IPAddr</ParaName><ParaValue>192.0.2.50</ParaValue>
      </Instance></OBJ_DHCPBIND_ID>
    </ajax_response_xml_root>
    """
    lan_static = parse_lan_dhcp(group_xml, relay_xml, "192.0.2.1", static_xml=static_xml)
    assert len(lan_static["static_leases"]) == 1
    assert lan_static["static_leases"][0]["mac"] == "aa:bb:cc:dd:ee:50"
    assert lan_static["static_leases"][0]["ip"] == "192.0.2.50"
    assert _page_session_token(r'_sessionTmpToken = "\x31\x32";') == "12"
    # Verify SPKI RSA-PKCS1v15 signing round-trip with a synthetic 512-bit public key DER
    def _der_len(n: int) -> bytes:
        if n < 0x80:
            return bytes([n])
        b = n.to_bytes((n.bit_length() + 7) // 8, "big")
        return bytes([0x80 | len(b)]) + b
    def _der_tlv(tag: int, body: bytes) -> bytes:
        return bytes([tag]) + _der_len(len(body)) + body
    test_n = (1 << 511) + 123456789123456789123456789123456789123456789123456789123456789
    n_der = b"\x00" + test_n.to_bytes(64, "big")
    e_der = (65537).to_bytes(3, "big")
    rsa_seq = _der_tlv(0x30, _der_tlv(0x02, n_der) + _der_tlv(0x02, e_der))
    spki = _der_tlv(0x30, _der_tlv(0x30, b"\x06\x01\x00") + _der_tlv(0x03, b"\x00" + rsa_seq))
    test_pem = "-----BEGIN PUBLIC KEY-----\n" + base64.b64encode(spki).decode() + "\n-----END PUBLIC KEY-----"
    assert _parse_spki_rsa(test_pem) == (test_n, 65537)
    enc = _rsa_pkcs1v15_encrypt_b64(test_pem, "a" * 32)
    assert len(base64.b64decode(enc)) == 64
    try:
        _para_rows("<!DOCTYPE foo [<!ENTITY xxe '1'>]><r/>")
    except AdapterError:
        pass
    else:
        raise AssertionError("DOCTYPE/ENTITY payload must fail")
    try:
        ZteH3600P("http://192.0.2.1", "u", "p").set_local_dns("10.0.0.2")
    except AdapterError:
        pass
    else:
        raise AssertionError("set_local_dns must reject private LAN IPs")
    ZteH3600P("http://192.0.2.1", "u", "p").logout()
    print("[zte-h3600p] self-check OK")


@contextmanager
def _modem_session_lock() -> Iterator[None]:
    """Serialize ZTE router sessions across timer polls and interactive ops calls."""
    candidates = [
        Path(os.environ["MODEM_LOCK_PATH"]) if os.environ.get("MODEM_LOCK_PATH") else None,
        Path("/var/lib/pi-gateway/modem-session.lock"),
        Path(tempfile.gettempdir()) / "pi-gateway-modem.lock",
    ]
    fh = None
    for cand in candidates:
        if cand is None:
            continue
        try:
            cand.parent.mkdir(parents=True, exist_ok=True)
            fh = open(cand, "a+", encoding="utf-8")
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            break
        except OSError:
            if fh is not None:
                fh.close()
                fh = None
    try:
        yield
    finally:
        if fh is not None:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            finally:
                fh.close()


def _refresh_snapshot(client: ZteH3600P, url: str, output: str) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
    telemetry = client.fetch_telemetry()
    devices, dhcp_leases, lan_tok = client.fetch_devices(wifi_info=telemetry.get("wifi"))
    lan_dhcp: dict[str, Any] = {}
    dhcp_reason = ""
    try:
        lan_dhcp = client.fetch_lan_dhcp(lan_token=lan_tok)
    except AdapterError as exc:
        dhcp_reason = str(exc)
        print(f"[zte-h3600p] WARN lan dhcp: {exc}", file=sys.stderr)
    collection = dict(getattr(client, "last_collection", {}) or {})
    collection["dhcp"] = {"ok": bool(lan_dhcp), "complete": bool(lan_dhcp), "reason": dhcp_reason}
    collection["wan"] = {"ok": bool(telemetry.get("wan")), "complete": bool(telemetry.get("wan")), "reason": "" if telemetry.get("wan") else "unavailable"}
    write_snapshot(
        output,
        url,
        devices,
        lan_dhcp=lan_dhcp or None,
        telemetry=telemetry or None,
        dhcp_leases=dhcp_leases or None,
        collection=collection,
    )
    return devices, lan_dhcp, telemetry


def main() -> int:
    parser = argparse.ArgumentParser(description="ZTE H3600P telemetry and control adapter")
    parser.add_argument("--self-check", action="store_true")
    parser.add_argument("--action", default="snapshot",
                        choices=("snapshot", "ping", "dhcp-reserve", "dhcp-unreserve", "guest-wifi", "local-dns", "reboot"))
    parser.add_argument("--output", default="")
    parser.add_argument("--url", default=os.environ.get("MODEM_URL", "https://192.168.1.1"))
    parser.add_argument("--username", default=os.environ.get("MODEM_USERNAME", ""))
    parser.add_argument("--password", default=os.environ.get("MODEM_PASSWORD", ""))
    parser.add_argument("--timeout", type=float, default=float(os.environ.get("MODEM_HTTP_TIMEOUT_SEC", "8")))
    parser.add_argument("--host", default="")
    parser.add_argument("--mac", default="")
    parser.add_argument("--ip", default="")
    parser.add_argument("--name", default="")
    parser.add_argument("--dns1", default="")
    parser.add_argument("--dns2", default="0.0.0.0")
    parser.add_argument("--state", choices=("on", "off"), default="off")
    args = parser.parse_args()
    if args.self_check:
        self_check()
        return 0
    if not args.username or not args.password or (args.action == "snapshot" and not args.output):
        print("[zte-h3600p] credentials/output missing", file=sys.stderr)
        return 2
    scheme = urllib.parse.urlsplit(args.url).scheme.lower()
    if scheme not in {"http", "https"} or not urllib.parse.urlsplit(args.url).hostname:
        print("[zte-h3600p] MODEM_URL must be http(s) URL", file=sys.stderr)
        return 2
    if scheme == "http" and os.environ.get("MODEM_ALLOW_HTTP", "false") != "true":
        print(
            "[zte-h3600p] HTTP modem login disabled; use HTTPS or MODEM_ALLOW_HTTP=true",
            file=sys.stderr,
        )
        return 2
    if scheme == "http":
        print(
            "[zte-h3600p] WARN: modem login HTTP; LAN traffic is not encrypted",
            file=sys.stderr,
        )

    lan_dhcp: dict[str, Any] = {}
    devices: list[dict[str, Any]] = []
    telemetry: dict[str, Any] = {}
    read_only_action = args.action in {"snapshot", "ping"}
    max_attempts = 2 if read_only_action else 1
    with _modem_session_lock():
        for attempt in range(max_attempts):
            client = ZteH3600P(args.url, args.username, args.password, args.timeout)
            try:
                client.login()
                if args.action == "snapshot":
                    devices, lan_dhcp, telemetry = _refresh_snapshot(client, args.url, args.output)
                elif args.action == "ping":
                    res = client.ping_diagnostic(args.host)
                    print(json.dumps(res, ensure_ascii=False))
                elif args.action == "dhcp-reserve":
                    res = client.add_dhcp_reservation(args.mac, args.ip, args.name)
                    if args.output:
                        try:
                            _refresh_snapshot(client, args.url, args.output)
                        except AdapterError as exc:
                            print(f"[zte-h3600p] WARN post-write snapshot refresh failed: {exc}", file=sys.stderr)
                    print(f"[zte-h3600p] DHCP reservation ({res.get('verification', 'unknown')}): {res['name']} {res['mac']} -> {res['ip']}")
                elif args.action == "dhcp-unreserve":
                    res = client.delete_dhcp_reservation(args.mac, protect_ip=os.environ.get("PI_STATIC_IP", ""))
                    if args.output:
                        try:
                            _refresh_snapshot(client, args.url, args.output)
                        except AdapterError as exc:
                            print(f"[zte-h3600p] WARN post-write snapshot refresh failed: {exc}", file=sys.stderr)
                    print(f"[zte-h3600p] DHCP reservation deleted ({res.get('verification', 'unknown')}): {res['mac']} ({res['ip']})")
                elif args.action == "guest-wifi":
                    updated = client.set_guest_wifi(args.state == "on")
                    if args.output:
                        try:
                            _refresh_snapshot(client, args.url, args.output)
                        except AdapterError as exc:
                            print(f"[zte-h3600p] WARN post-write snapshot refresh failed: {exc}", file=sys.stderr)
                    verified = sum(1 for item in updated if item.get("verification") == "verified")
                    applied = sum(1 for item in updated if item.get("applied"))
                    status_lbl = "verified" if verified == len(updated) else ("partial" if applied < len(updated) else "uncertain")
                    print(f"[zte-h3600p] Guest Wi-Fi {'enabled' if args.state == 'on' else 'disabled'} ({status_lbl}): {verified}/{len(updated)} verified")
                elif args.action == "local-dns":
                    res = client.set_local_dns(args.dns1, args.dns2)
                    if args.output:
                        try:
                            _refresh_snapshot(client, args.url, args.output)
                        except AdapterError as exc:
                            print(f"[zte-h3600p] WARN post-write snapshot refresh failed: {exc}", file=sys.stderr)
                    print(f"[zte-h3600p] LocalDNS ({res['verification']}): dns1={res['dns1']} dns2={res['dns2']}")
                    if res.get("verification") != "verified":
                        print(
                            f"[zte-h3600p] local-dns verification failed: {res.get('verification')}",
                            file=sys.stderr,
                        )
                        return 1
                elif args.action == "reboot":
                    client.reboot()
                    print("[zte-h3600p] Modem reboot triggered")
                break
            except AdapterError as exc:
                if read_only_action and attempt == 0 and str(exc) == "router session expired":
                    print("[zte-h3600p] session expired; renewing once", file=sys.stderr)
                else:
                    print(f"[zte-h3600p] {args.action} failed: {exc}", file=sys.stderr)
                    return 1
            finally:
                client.logout()
    if args.action != "snapshot":
        return 0
    pi_ip = os.environ.get("PI_STATIC_IP", "").strip()
    if lan_dhcp.get("dns1") and pi_ip and lan_dhcp["dns1"] != pi_ip:
        print(
            f"[zte-h3600p] WARN panel DNS1={lan_dhcp['dns1']} != Pi {pi_ip}",
            file=sys.stderr,
        )
    if lan_dhcp.get("relay_enable"):
        print("[zte-h3600p] WARN DHCP relay acik — LAN DISCOVER yutulur", file=sys.stderr)
    extra = ""
    if lan_dhcp.get("dns1"):
        extra = f" dns1={lan_dhcp['dns1']} dns2={lan_dhcp.get('dns2') or '-'}"
    sys_info = telemetry.get("system") or {}
    if sys_info:
        extra += f" cpu={sys_info.get('cpu_pct', '?')}% mem={sys_info.get('mem_pct', '?')}%"
    print(f"[zte-h3600p] snapshot updated: {len(devices)} devices{extra}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
