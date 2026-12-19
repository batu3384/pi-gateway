"""Read bounded, recent evidence for the gateway dashboard without opening user databases."""

from datetime import datetime
import json
import os
from pathlib import Path
import time


def recent_summary(path: Path, max_age: int = 720, now: float | None = None) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        stamp = datetime.fromisoformat(data["ts"].replace("Z", "+00:00"))
        if stamp.tzinfo:
            age = (time.time() if now is None else now) - stamp.timestamp()
            if 0 <= age <= max_age:
                return {**data, "age_seconds": int(age)}
    except (OSError, KeyError, AttributeError, ValueError, TypeError, OverflowError):
        return {}
    return {}


def dns_coverage(path: Path, now: float | None = None) -> dict:
    limit = os.getenv("ADGUARD_DNS_COVERAGE_STATE_MAX_AGE_SEC") or "1200"
    state = recent_summary(path, int(limit) if limit.isdecimal() else 1200, now)
    status = state.get("status")
    if status == "off":
        return {"status": "off", "age_seconds": state["age_seconds"]}
    if status not in ("ok", "warn", "fail"):
        return {}
    total, using, pct = (state.get(k) for k in ("active_devices", "using_pi_dns", "coverage_percent"))
    if not all(type(n) is int for n in (total, using, pct)):
        return {}
    if not 0 <= using <= total or not total or pct != round(100 * using / total):
        return {}
    return state


def observations(state_dir: Path, metrics_dir: Path, watch: bool) -> dict:
    net = recent_summary(state_dir / "network-intel-summary.json") if watch else {}
    digest = recent_summary(state_dir / "log-digest.json")
    fresh = net.get("source_fresh") is True
    sources = net.get("sources") or {}
    comparison = net.get("comparison_7d") or {}
    mt = net.get("modem_telemetry") or {}
    data = {
        "net_intel_source_fresh": int(fresh),
        "net_intel_online": net.get("online_total", -1) if fresh else -1,
        "net_intel_unknown": net.get("unknown_online", -1) if fresh else -1,
        "net_intel_native_online": net.get("native_online", -1) if fresh else -1,
        "net_intel_netalert_only": net.get("netalert_only_now", -1) if fresh else -1,
        "net_intel_paired_scans_7d": comparison.get("scans", -1),
        "net_intel_modem_missing": int(bool(net.get("modem_enabled")) and not sources.get("modem")),
        "net_intel_netalert_missing": int(bool(net.get("netalert_enabled")) and not sources.get("netalertx")),
        "modem_cpu_pct": mt.get("cpu_pct", -1) if fresh else -1,
        "modem_mem_pct": mt.get("mem_pct", -1) if fresh else -1,
        "modem_wan_up": mt.get("wan_up", -1) if fresh else -1,
        "modem_wifi_clients": mt.get("wifi_clients", -1) if fresh else -1,
        "modem_lan_clients": mt.get("lan_clients", -1) if fresh else -1,
        "modem_wifi_rssi_min": mt.get("wifi_rssi_min_dbm", 0) if fresh else 0,
        "log_errors_24h": digest.get("errors_24h", -1),
        "log_warnings_24h": digest.get("warnings_24h", -1),
        "failed_units_count": digest.get("failed_units_count", -1),
        "log_incomplete": int(not digest or bool(digest.get("unavailable"))),
    }
    prom = metrics_dir / "pi_gateway_openbot.prom"
    metrics = {}
    try:
        # Watchdog interval: 2 minutes. Never turn a stopped exporter into perpetual green.
        if 0 <= time.time() - prom.stat().st_mtime <= 360:
            for line in prom.read_text(encoding="utf-8").splitlines():
                if line.startswith(("pi_openbot_", "pi_personal_ops_")):
                    key, value = line.split()
                    if value.isdigit():
                        metrics[key] = int(value)
    except (OSError, ValueError):
        metrics.clear()
    data["openbot_active"] = metrics.get("pi_openbot_active", -1)
    for kind, key in (("current", "mem"), ("max", "max")):
        size = metrics.get(f'pi_openbot_agents_memory_bytes{{kind="{kind}"}}', -1)
        data[f"openbot_agents_{key}_mib"] = size // 1048576 if size > 0 else -1
    data["openbot_agents_oom_kills"] = metrics.get('pi_openbot_agents_cgroup_events_total{event="oom_kill"}', -1)
    po = metrics if metrics.get("pi_personal_ops_available") == 1 else {}
    for field in ("open_tasks", "pending_handoffs", "gmail_ok"):
        data[f"po_{field}"] = po.get(f"pi_personal_ops_{field}", -1)
    failed = [po.get(f"pi_personal_ops_dead_letter_{key}", -1) for key in ("deliveries", "handoffs")]
    data["po_dead_letters"] = sum(failed) if min(failed) >= 0 else -1
    return data


def public_state(data: dict) -> dict:
    # Private state can contain device names, addresses and free-form recovery details.
    return {k: v for k, v in data.items() if k not in {"who_home", "last_ssd_incident"}}
