#!/usr/bin/env python3
"""DNS/panel gecikme + kim-evde — state.json / Prometheus textfile."""
from __future__ import annotations

import json
import os
from pathlib import Path
import socket
import statistics
import struct
import time
import urllib.error
import urllib.request
from typing import Any

from gateway_observations import recent_summary


def _dns_query_ms(server: str = "127.0.0.1", name: str = "example.com", timeout: float = 2.0) -> int:
    """Minimal DNS A query — stdlib only. Requires QR=1, NOERROR, and >=1 answer RR. Fail → -1."""
    labels = name.encode("ascii").split(b".")
    qname = b"".join(bytes([len(x)]) + x for x in labels) + b"\x00"
    tid = os.getpid() & 0xFFFF
    header = struct.pack("!HHHHHH", tid, 0x0100, 1, 0, 0, 0)
    question = qname + struct.pack("!HH", 1, 1)
    payload = header + question
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(timeout)
    t0 = time.perf_counter()
    try:
        sock.sendto(payload, (server, 53))
        data, _ = sock.recvfrom(512)
        ms = int((time.perf_counter() - t0) * 1000)
        if len(data) < 12:
            return -1
        rtid, flags, _qd, ancount, _ns, _ar = struct.unpack("!HHHHHH", data[:12])
        if rtid != tid or (flags & 0x8000) == 0 or (flags & 0x000F) != 0 or ancount < 1:
            return -1
        return max(ms, 0)
    except (OSError, TimeoutError, struct.error):
        return -1
    finally:
        sock.close()


def _tcp_connect_ms(host: str, port: int, timeout: float = 1.5) -> int:
    """Measure pure TCP handshake RTT without sending payload. Fail → -1."""
    t0 = time.perf_counter()
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return max(int((time.perf_counter() - t0) * 1000), 0)
    except (OSError, TimeoutError, ValueError):
        return -1


def _probe_gateway_ms(gateway_ip: str) -> int:
    if not gateway_ip:
        return -1
    for port in (443, 80):
        ms = _tcp_connect_ms(gateway_ip, port, timeout=1.0)
        if ms >= 0:
            return ms
    return -1


def _probe_wan_targets(raw_targets: str) -> tuple[int, int, int]:
    """Probe independent external TCP targets. Returns (median_ms, ok_count, total_count)."""
    targets: list[tuple[str, int]] = []
    for token in raw_targets.split(","):
        token = token.strip()
        if not token or ":" not in token:
            continue
        host, port_s = token.rsplit(":", 1)
        try:
            port = int(port_s)
        except ValueError:
            continue
        if host and 1 <= port <= 65535:
            targets.append((host, port))
    if not targets:
        return -1, 0, 0
    latencies: list[int] = []
    for host, port in targets:
        ms = _tcp_connect_ms(host, port, timeout=1.5)
        if ms >= 0:
            latencies.append(ms)
    median_ms = int(statistics.median(latencies)) if latencies else -1
    return median_ms, len(latencies), len(targets)


def classify_internet_quality(
    *,
    dns_ms: int,
    gateway_ms: int,
    wan_ms: int,
    wan_ok: int,
    wan_total: int,
) -> tuple[str, int]:
    """Deterministic internet quality verdict separating DNS, LAN gateway, and WAN/ISP layers."""
    if wan_total <= 0:
        if dns_ms >= 0:
            return "ok", 1
        return "dns_issue", 2
    if gateway_ms < 0 and wan_ok == 0:
        return "lan_issue", 3
    if wan_ok == 0:
        return "wan_down", 4
    if dns_ms < 0:
        return "dns_issue", 2
    if wan_ok < wan_total or wan_ms > 120:
        return "isp_degraded", 5
    return "ok", 1


def _http_ms(url: str, timeout: float = 3.0) -> int:
    t0 = time.perf_counter()
    req = urllib.request.Request(
        url,
        method="GET",
        headers={"User-Agent": "pi-gateway-probe", "Connection": "close"},
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as resp:  # noqa: S310
            resp.read(64)
        return max(int((time.perf_counter() - t0) * 1000), 0)
    except urllib.error.HTTPError as exc:
        if exc.code in (200, 301, 302, 401, 403):
            return max(int((time.perf_counter() - t0) * 1000), 0)
        return -1
    except (OSError, TimeoutError, ValueError):
        return -1


def _median_dns_ms(names: tuple[str, ...], samples: int = 3) -> tuple[int, int]:
    values: list[int] = []
    failures = 0
    for name in names:
        for _ in range(samples):
            value = _dns_query_ms(name=name)
            if value < 0:
                failures += 1
            else:
                values.append(value)
    return (int(statistics.median(values)) if values else -1, failures)


def _who_home() -> tuple[int, str, bool | None]:
    remote = os.environ.get("REMOTE_DIR", os.path.expanduser("~/pi-gateway"))
    if os.environ.get("LAN_WATCH_ENABLED", "true") == "true":
        state = Path(os.environ.get("PI_GATEWAY_STATE_JSON") or "/var/lib/pi-gateway/state.json")
        summary = recent_summary(state.with_name("network-intel-summary.json"))
        count = summary.get("online_total", -1) if summary.get("source_fresh") is True else -1
        return count, "", summary.get("netalert_db_readable")
    if (os.environ.get("ENABLE_NETALERTX") or "false") != "true":
        return -1, "", None
    db = os.environ.get("NETALERTX_DB") or os.path.join(remote, "data", "netalertx", "db", "app.db")
    py = os.path.join(os.path.dirname(__file__), "netalert-devices.py")
    if not os.path.isfile(db) or not os.path.isfile(py):
        return -1, "", False
    try:
        import importlib.util

        spec = importlib.util.spec_from_file_location("netalert_devices", py)
        if spec is None or spec.loader is None:
            return -1, "", False
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        devices = mod.online_devices(db)
        names = [d.get("name") or d.get("ip") or "?" for d in devices]
        return len(names), ", ".join(names[:12]), True
    except Exception:
        return -1, "", False


def probe() -> dict[str, Any]:
    dns_ms, dns_failures = _median_dns_ms(("example.com",), samples=3)
    video_dns_ms, video_dns_failures = -1, 0
    if os.environ.get("GATEWAY_VIDEO_DNS_PROBE", "false").lower() in ("1", "true", "yes"):
        video_dns_ms, video_dns_failures = _median_dns_ms(
            ("googlevideo.com", "ytimg.com"), samples=2
        )
    port = os.environ.get("ADGUARD_WEB_PORT", "8080")
    panel_ms = _http_ms(f"http://127.0.0.1:{port}/")
    gateway_ip = os.environ.get("LAN_GATEWAY", "192.168.1.1").strip()
    gateway_ms = _probe_gateway_ms(gateway_ip)
    wan_ms, wan_ok, wan_total = -1, 0, 0
    if os.environ.get("GATEWAY_WAN_PROBE_ENABLED", "true").lower() in ("1", "true", "yes"):
        wan_targets = os.environ.get("GATEWAY_WAN_PROBE_TARGETS", "1.1.1.1:443,9.9.9.9:443")
        wan_ms, wan_ok, wan_total = _probe_wan_targets(wan_targets)
    iq_status, iq_code = classify_internet_quality(
        dns_ms=dns_ms,
        gateway_ms=gateway_ms,
        wan_ms=wan_ms,
        wan_ok=wan_ok,
        wan_total=wan_total,
    )
    n, who, readable = _who_home()
    return {
        "dns_latency_ms": dns_ms,
        "dns_probe_failures": dns_failures,
        "video_dns_latency_ms": video_dns_ms,
        "video_dns_probe_failures": video_dns_failures,
        "panel_latency_ms": panel_ms,
        "gateway_latency_ms": gateway_ms,
        "gateway_up": int(gateway_ms >= 0),
        "wan_probe_latency_ms": wan_ms,
        "wan_probe_targets_ok": wan_ok,
        "wan_probe_targets_total": wan_total,
        "internet_quality_status": iq_status,
        "internet_quality_code": iq_code,
        "hosts_online": n,
        "who_home": who,
        "netalert_db_readable": readable,
    }


def prom_lines(data: dict[str, Any]) -> str:
    readable = data.get("netalert_db_readable")
    return (
        "# TYPE pi_gateway_probe_timestamp_seconds gauge\n"
        f"pi_gateway_probe_timestamp_seconds {int(time.time())}\n"
        "# HELP pi_gateway_dns_latency_ms Local DNS A query latency (-1 fail)\n"
        "# TYPE pi_gateway_dns_latency_ms gauge\n"
        f"pi_gateway_dns_latency_ms {int(data.get('dns_latency_ms', -1))}\n"
        "# HELP pi_gateway_dns_probe_failures DNS probe failures in current sample\n"
        "# TYPE pi_gateway_dns_probe_failures gauge\n"
        f"pi_gateway_dns_probe_failures {int(data.get('dns_probe_failures', 0))}\n"
        "# HELP pi_gateway_video_dns_latency_ms Median local DNS latency for video host samples\n"
        "# TYPE pi_gateway_video_dns_latency_ms gauge\n"
        f"pi_gateway_video_dns_latency_ms {int(data.get('video_dns_latency_ms', -1))}\n"
        "# HELP pi_gateway_video_dns_probe_failures Video DNS probe failures in current sample\n"
        "# TYPE pi_gateway_video_dns_probe_failures gauge\n"
        f"pi_gateway_video_dns_probe_failures {int(data.get('video_dns_probe_failures', 0))}\n"
        "# HELP pi_gateway_panel_latency_ms AdGuard UI HTTP latency (-1 fail)\n"
        "# TYPE pi_gateway_panel_latency_ms gauge\n"
        f"pi_gateway_panel_latency_ms {int(data.get('panel_latency_ms', -1))}\n"
        "# HELP pi_gateway_lan_gateway_latency_ms LAN router TCP connect latency (-1 fail)\n"
        "# TYPE pi_gateway_lan_gateway_latency_ms gauge\n"
        f"pi_gateway_lan_gateway_latency_ms {int(data.get('gateway_latency_ms', -1))}\n"
        "# HELP pi_gateway_wan_probe_latency_ms Median TCP latency to independent external targets (-1 fail)\n"
        "# TYPE pi_gateway_wan_probe_latency_ms gauge\n"
        f"pi_gateway_wan_probe_latency_ms {int(data.get('wan_probe_latency_ms', -1))}\n"
        "# HELP pi_gateway_wan_probe_targets_ok Number of reachable independent external targets (0..2)\n"
        "# TYPE pi_gateway_wan_probe_targets_ok gauge\n"
        f"pi_gateway_wan_probe_targets_ok {int(data.get('wan_probe_targets_ok', 0))}\n"
        "# TYPE pi_gateway_wan_probe_targets_total gauge\n"
        f"pi_gateway_wan_probe_targets_total {int(data.get('wan_probe_targets_total', 0))}\n"
        "# HELP pi_gateway_internet_quality_status 1 ok, 2 dns_issue, 3 lan_issue, 4 wan_down, 5 isp_degraded\n"
        "# TYPE pi_gateway_internet_quality_status gauge\n"
        f"pi_gateway_internet_quality_status {int(data.get('internet_quality_code', 0))}\n"
        "# HELP pi_gateway_hosts_online Current LAN inventory size (-1 unknown)\n"
        "# TYPE pi_gateway_hosts_online gauge\n"
        f"pi_gateway_hosts_online {int(data.get('hosts_online', 0))}\n"
        "# HELP pi_gateway_netalert_db_readable 1 when NetAlertX SQLite is readable (-1 disabled or unknown)\n"
        "# TYPE pi_gateway_netalert_db_readable gauge\n"
        f"pi_gateway_netalert_db_readable {int(readable) if isinstance(readable, bool) else -1}\n"
    )


def self_check() -> None:
    q = b"".join(bytes([len(x)]) + x for x in b"example.com".split(b".")) + b"\x00"
    assert q.startswith(b"\x07example")
    lines = prom_lines(
        {
            "dns_latency_ms": 12,
            "panel_latency_ms": 80,
            "hosts_online": 3,
            "netalert_db_readable": True,
        }
    )
    assert "pi_gateway_dns_latency_ms 12" in lines
    assert "pi_gateway_video_dns_latency_ms -1" in lines
    assert "pi_gateway_netalert_db_readable 1" in lines
    from unittest.mock import patch

    with patch(
        f"{__name__}._dns_query_ms",
        side_effect=[30, 10, 20],
    ):
        assert _median_dns_ms(("example.com",), samples=3) == (20, 0)
    print("[gateway-probes] self-check OK")


if __name__ == "__main__":
    import sys

    if "--self-check" in sys.argv:
        self_check()
        raise SystemExit(0)
    data = probe()
    if "--json" in sys.argv:
        json.dump(data, sys.stdout, ensure_ascii=False)
        sys.stdout.write("\n")
    else:
        sys.stdout.write(prom_lines(data))
        json.dump(data, sys.stdout, ensure_ascii=False)
        sys.stdout.write("\n")
