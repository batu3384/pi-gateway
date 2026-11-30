#!/usr/bin/env python3
"""Read-only ZTE H3600P client inventory adapter.

Firmware endpoints are private and can change without notice. Keep this
adapter fail-soft: a malformed or expired response must never replace the
last known snapshot.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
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
from typing import Any
from xml.etree import ElementTree as ET

SCHEMA_VERSION = 1
SUCCESS_MARKERS = frozenset({"", "OK", "SUCC", "SUCCESS"})
MAC_RE = re.compile(r"^(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}$", re.I)
IP_RE = re.compile(r"^(?:\d{1,3}\.){3}\d{1,3}$")
FIELD_ALIASES = {
    "mac": "mac",
    "macaddr": "mac",
    "macaddress": "mac",
    "macaddrress": "mac",
    "ip": "ip",
    "ipaddress": "ip",
    "ipv4": "ip",
    "ipv4address": "ip",
    "hostname": "name",
    "host": "name",
    "name": "name",
    "devname": "name",
    "aliasname": "label",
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
    "active": "active",
    "linktime": "link_time",
    "connecttime": "connect_time",
    "leasetime": "lease_time",
    "remainingleasetime": "lease_time",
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
        form: dict[str, Any] | None = None,
    ) -> str:
        query = dict(params or {})
        query.setdefault("_", self._next_guid())
        url = f"{self.base_url}{path}"
        encoded = urllib.parse.urlencode(query)
        if encoded:
            url = f"{url}{'&' if '?' in url else '?'}{encoded}"
        data = urllib.parse.urlencode(form).encode() if form is not None else None
        request = urllib.request.Request(
            url,
            data=data,
            headers={
                "User-Agent": "Mozilla/5.0 Pi-Gateway modem inventory",
                "Accept": "application/json, text/xml, */*",
                "X-Requested-With": "XMLHttpRequest",
                "Referer": f"{self.base_url}/",
                "Content-Type": "application/x-www-form-urlencoded",
            },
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
                self.request("/")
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

    def fetch_devices(self) -> list[dict[str, Any]]:
        endpoints = (
            ("hiddenData", "accessdev_data", {"DeveiceType": "ALL"}, "ALL"),
            ("hiddenData", "accessdev_data", {"DeveiceType": "WLAN"}, "WLAN"),
            ("menuData", "Localnet_Lan_Clinet_lua.lua", {}, "LAN"),
            ("menuData", "accessdev_landevs_lua.lua", {}, "LAN"),
            ("menuData", "accessdev_ssiddev_lua.lua", {}, "WLAN"),
            ("menuData", "wlan_status_lua.lua", {}, "WLAN"),
            ("menuData", "topo_lua.lua", {"Action": "GetALLClients"}, "TOPOLOGY"),
        )
        raw: list[dict[str, Any]] = []
        expired = False
        for type_name, tag, extra_params, network in endpoints:
            try:
                payload = self.request(
                    "/",
                    params={"_type": type_name, "_tag": tag, **extra_params},
                )
                raw.extend(parse_response(payload, f"{tag}:{network}"))
            except AdapterError as exc:
                if str(exc) == "router session expired":
                    expired = True
                continue
        devices = merge_devices(raw)
        if not devices:
            if expired:
                raise AdapterError("router session expired")
            raise AdapterError("no valid device records in router responses")
        return devices

    def fetch_lan_dhcp(self) -> dict[str, Any]:
        html = self.request("/", params={"_type": "menuView", "_tag": "lanMgrIpv4"})
        token = _page_session_token(html) or self.session_token
        if not token:
            raise AdapterError("lan dhcp session token empty")
        self.session_token = token
        group_xml = self.request(
            "/",
            params={
                "_type": "menuData",
                "_tag": "Localnet_Lan_group_lua.lua",
                "_sessionTOKEN": token,
            },
        )
        relay_xml = self.request(
            "/",
            params={
                "_type": "menuData",
                "_tag": "Localnet_Lan_dhcp_enable_lua.lua",
                "_sessionTOKEN": token,
            },
        )
        static_xml = ""
        try:
            static_xml = self.request(
                "/",
                params={
                    "_type": "menuData",
                    "_tag": "Localnet_LanMgrIpv4_DHCPStaticRule_lua.lua",
                    "_sessionTOKEN": token,
                },
            )
        except AdapterError:
            static_xml = ""
        gateway_ip = os.environ.get("LAN_GATEWAY") or os.environ.get("MODEM_GATEWAY") or "192.168.1.1"
        return parse_lan_dhcp(group_xml, relay_xml, gateway_ip, static_xml=static_xml)


def write_snapshot(
    path: str,
    base_url: str,
    devices: list[dict[str, Any]],
    lan_dhcp: dict[str, Any] | None = None,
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
    merged = merge_devices(parsed + [{"mac": parsed[0]["mac"], "ip": "", "name": "M2003J15SC", "source": "topology"}])
    assert len(merged) == 1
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
    try:
        _para_rows("<!DOCTYPE foo [<!ENTITY xxe '1'>]><r/>")
    except AdapterError:
        pass
    else:
        raise AssertionError("DOCTYPE/ENTITY payload must fail")
    ZteH3600P("http://192.0.2.1", "u", "p").logout()
    print("[zte-h3600p] self-check OK")


def main() -> int:
    parser = argparse.ArgumentParser(description="ZTE H3600P read-only inventory snapshot")
    parser.add_argument("--self-check", action="store_true")
    parser.add_argument("--output", default="")
    parser.add_argument("--url", default=os.environ.get("MODEM_URL", "https://192.168.1.1"))
    parser.add_argument("--username", default=os.environ.get("MODEM_USERNAME", ""))
    parser.add_argument("--password", default=os.environ.get("MODEM_PASSWORD", ""))
    parser.add_argument("--timeout", type=float, default=float(os.environ.get("MODEM_HTTP_TIMEOUT_SEC", "8")))
    args = parser.parse_args()
    if args.self_check:
        self_check()
        return 0
    if not args.output or not args.username or not args.password:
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
    for attempt in range(2):
        client = ZteH3600P(args.url, args.username, args.password, args.timeout)
        lan_dhcp = {}
        try:
            client.login()
            devices = client.fetch_devices()
            try:
                lan_dhcp = client.fetch_lan_dhcp()
            except AdapterError as exc:
                print(f"[zte-h3600p] WARN lan dhcp: {exc}", file=sys.stderr)
            write_snapshot(args.output, args.url, devices, lan_dhcp=lan_dhcp or None)
            break
        except AdapterError as exc:
            if attempt == 0 and str(exc) == "router session expired":
                print("[zte-h3600p] session expired; renewing once", file=sys.stderr)
            else:
                print(f"[zte-h3600p] snapshot not updated: {exc}", file=sys.stderr)
                return 1
        finally:
            client.logout()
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
    print(f"[zte-h3600p] snapshot updated: {len(devices)} devices{extra}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
