"""Read bounded, recent evidence for the gateway dashboard without opening user databases."""

from datetime import datetime
import json
import os
from pathlib import Path
import time
import urllib.error
import urllib.parse
import urllib.request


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


def _read_json_dict(path: Path) -> dict:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def _read_prom_ints(path: Path, prefixes: tuple[str, ...], max_age_sec: int) -> dict[str, int]:
    out: dict[str, int] = {}
    try:
        if not 0 <= time.time() - path.stat().st_mtime <= max_age_sec:
            return out
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith(prefixes):
                parts = line.split()
                if len(parts) == 2 and (parts[1].isdigit() or (parts[1].startswith("-") and parts[1][1:].isdigit())):
                    out[parts[0]] = int(parts[1])
    except (OSError, ValueError):
        out.clear()
    return out


def _vm_scalar(base_url: str, expr: str, timeout: float = 1.5) -> float | None:
    try:
        url = f"{base_url.rstrip('/')}/api/v1/query?" + urllib.parse.urlencode({"query": expr})
        with urllib.request.urlopen(url, timeout=timeout) as resp:  # noqa: S310
            payload = json.loads(resp.read(65536).decode("utf-8"))
        rows = (payload.get("data") or {}).get("result") or []
        if not rows:
            return None
        return float(rows[0]["value"][1])
    except (OSError, ValueError, KeyError, TypeError, urllib.error.URLError):
        return None


def dns_sli_from_vm(vm_url: str = "") -> dict[str, float]:
    """Query local VictoriaMetrics for ADR-012 24h/30d DNS availability SLI and scrape coverage."""
    base = (vm_url or os.getenv("VM_QUERY_URL", "")).strip()
    if not base:
        return {
            "dns_sli_24h_pct": -1.0,
            "dns_sli_30d_pct": -1.0,
            "dns_sli_30d_coverage_pct": -1.0,
        }
    sel = 'gatus_results_endpoint_success{group="dns",name=~"AdGuard local rewrite|AdGuard recursive|AdGuard blocking"}'
    sli_24h = _vm_scalar(
        base,
        f"(100 * min(avg_over_time({sel}[24h]))) and (min(count_over_time({sel}[24h])) >= 2851) and (count(count_over_time({sel}[24h])) == 3)",
    )
    sli_30d = _vm_scalar(
        base,
        f"(100 * min(avg_over_time({sel}[30d]))) and (min(count_over_time({sel}[30d])) >= 85536) and (count(count_over_time({sel}[30d])) == 3)",
    )
    cov_30d = _vm_scalar(
        base,
        f"clamp_max(100 * (sum(count_over_time({sel}[30d])) or vector(0)) / 259200, 100)",
    )
    return {
        "dns_sli_24h_pct": round(sli_24h, 3) if sli_24h is not None else -1.0,
        "dns_sli_30d_pct": round(sli_30d, 3) if sli_30d is not None else -1.0,
        "dns_sli_30d_coverage_pct": round(cov_30d, 1) if cov_30d is not None else -1.0,
    }


def observations(state_dir: Path, metrics_dir: Path, watch: bool) -> dict:
    net = recent_summary(state_dir / "network-intel-summary.json") if watch else {}
    digest = recent_summary(state_dir / "log-digest.json")
    fresh = net.get("source_fresh") is True
    sources = net.get("sources") or {}
    comparison = net.get("comparison_7d") or {}
    mt = net.get("modem_telemetry") or {}
    wt = net.get("wan_traffic") or {}
    data: dict = {
        "net_intel_source_fresh": int(fresh),
        "net_intel_collection_complete": int(bool(sources.get("modem_complete", True))) if fresh else -1,
        "net_intel_online": net.get("online_total", -1) if fresh else -1,
        "net_intel_unknown": net.get("unknown_online", -1) if fresh else -1,
        "net_intel_stale": net.get("stale_total", -1) if fresh else -1,
        "net_intel_dns_verified_15m": net.get("dns_verified_15m", -1) if fresh else -1,
        "net_intel_dns_verified_24h": net.get("dns_verified_24h", -1) if fresh else -1,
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
        "wan_today_rx_gib": round(wt.get("today_rx_bytes", 0) / (1024 ** 3), 2) if wt else -1.0,
        "wan_today_tx_gib": round(wt.get("today_tx_bytes", 0) / (1024 ** 3), 2) if wt else -1.0,
        "wan_month_rx_gib": round(wt.get("month_rx_bytes", 0) / (1024 ** 3), 2) if wt else -1.0,
        "wan_month_tx_gib": round(wt.get("month_tx_bytes", 0) / (1024 ** 3), 2) if wt else -1.0,
        "log_errors_24h": digest.get("errors_24h", -1),
        "log_warnings_24h": digest.get("warnings_24h", -1),
        "failed_units_count": digest.get("failed_units_count", -1),
        "log_incomplete": int(not digest or bool(digest.get("unavailable"))),
    }
    # OpenBot watchdog textfile (2 min interval -> 6 min freshness bound)
    metrics = _read_prom_ints(metrics_dir / "pi_gateway_openbot.prom", ("pi_openbot_", "pi_personal_ops_"), 360)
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

    # Quake feed health (10s poll -> 180s freshness bound)
    q_metrics = _read_prom_ints(metrics_dir / "pi_gateway_quake.prom", ("pi_gateway_quake_",), 180)
    data["quake_sources_ok"] = q_metrics.get("pi_gateway_quake_sources_ok", -1)
    data["quake_status"] = q_metrics.get("pi_gateway_quake_status", -1)

    # Gateway outbox persistent accounting
    ob_metrics = _read_prom_ints(metrics_dir / "pi_gateway_notify_outbox.prom", ("pi_gateway_notify_outbox_",), 900)
    data["outbox_pending"] = ob_metrics.get("pi_gateway_notify_outbox_pending", -1)
    data["outbox_unreadable"] = ob_metrics.get("pi_gateway_notify_outbox_unreadable", -1)
    data["outbox_expired_total"] = ob_metrics.get("pi_gateway_notify_outbox_expired_total", -1)

    # Backup Passport (Pi snapshot -> Mac snapshot -> Restore drill lineage)
    pi_snap = _read_json_dict(state_dir / "last-local-snapshot.json")
    mac_snap = _read_json_dict(state_dir / "last-offsite-snapshot.json")
    drill_snap = _read_json_dict(state_dir / "last-restore-drill.json")
    pi_id = str(pi_snap.get("snapshot_id") or "")[:8]
    mac_id = str(mac_snap.get("snapshot_id") or "")[:8]
    drill_id = str(drill_snap.get("snapshot_id") or "")[:8]
    data["backup_pi_snapshot_id"] = pi_id
    data["backup_mac_snapshot_id"] = mac_id
    data["backup_drill_snapshot_id"] = drill_id
    data["backup_sync_pending"] = int(bool(pi_id and mac_id and pi_id != mac_id))
    data["backup_drill_matches_mac"] = int(bool(mac_id and drill_id and mac_id == drill_id))

    data.update(dns_sli_from_vm())
    return data


def public_state(data: dict) -> dict:
    # Private state can contain device names, addresses and free-form recovery details.
    return {k: v for k, v in data.items() if k not in {"who_home", "last_ssd_incident"}}
