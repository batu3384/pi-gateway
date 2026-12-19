"""Read-only Jarvis reports from the local VictoriaMetrics and deployment ledger."""

from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime
import json
import math
from pathlib import Path
import re
import sqlite3
from statistics import median
import time
from urllib.parse import urlencode
from urllib.request import ProxyHandler, build_opener

DAY = 86400
STATE = Path("/var/lib/pi-gateway")
DNS = "pi_gateway_dns_latency_ms"
QUALITY = "pi_gateway_internet_quality_status"
MEM = 'pi_openbot_memory_bytes{kind="current"}'
LOAD = "node_load1"
SSD = "pi_gateway_ssd_usage_percent"
WAN = "pi_gateway_wan_probe_targets_total"
CLIENT = build_opener(ProxyHandler({}))


def series(query, start, end, step):
    params = urlencode(dict(query=query, start=start, end=end, step=step))
    with CLIENT.open("http://127.0.0.1:9090/api/v1/query_range?" + params, timeout=3) as response:
        rows = json.loads(response.read(1024 * 1024))["data"]["result"]
    if len(rows) != 1:
        return {}
    return {int(t): float(v) for t, v in rows[0]["values"] if math.isfinite(float(v))}


def blackbox(now, at=None):
    if at is not None and not now - 30 * DAY <= at <= now:
        raise ValueError("timestamp outside retention window")
    if at is None:
        history = series(f"last_over_time({QUALITY}[30s])", now - DAY, now, 30)
        starts = [t for t, value in sorted(history.items()) if value > 1 and history.get(t - 30) == 1]
        at = starts[-1] if starts else now
        origin = "transition" if starts else "current"
    else:
        origin = "manual"
    end = min(at + 300, now)
    metrics = {
        "probe_at": "pi_gateway_probe_timestamp_seconds",
        "quality": QUALITY,
        "dns_ms": DNS,
        "gateway_ms": "pi_gateway_lan_gateway_latency_ms",
        "wan_ms": "pi_gateway_wan_probe_latency_ms",
        "ok": "pi_gateway_wan_probe_targets_ok",
        "total": WAN,
        "rx": "pi_gateway_modem_wan_rx_bytes",
        "tx": "pi_gateway_modem_wan_tx_bytes",
        "load": LOAD,
        "mem_bytes": MEM,
    }
    traces = {k: series(f"last_over_time({q}[30s])", at - 300, end, 30) for k, q in metrics.items()}
    samples = []
    for t in range(at - 300, end + 1, 30):
        item = {k: points.get(t) for k, points in traces.items()}
        for key in ("rx", "tx"):
            old = traces[key].get(t - 30)
            new = item.pop(key)
            item[key + "_delta_bytes"] = (
                new - old if old is not None and new is not None and new >= old >= 0 else None
            )
        code = item.pop("quality")
        state = {1: "ok", 2: "dns", 3: "gateway", 4: "wan", 5: "degraded"}.get(code, "unknown")
        if not item["probe_at"] or not 0 <= t - item["probe_at"] <= 420:
            state = "unknown"
        elif not item["total"] and state != "dns":
            state = "unknown"
        if state == "degraded" and item["ok"] is not None and item["ok"] < item["total"]:
            state = "partial_target_failure"
        samples.append({"offset_s": t - at, "state": state, **item})
    return {"at_unix": at, "origin": origin, "preliminary": end < at + 300, "samples": samples}


def releases(root):
    ledger = root / "release-history"
    lines = ledger.read_text().splitlines() if ledger.exists() else []
    marker = root / "deployed-version"
    if marker.is_file():
        line = "deployed-version " + marker.read_text().strip()
        if line not in lines:
            lines.append(line)
    entries = []
    for line in lines:
        match = re.fullmatch(
            r"(deploy-attempted|deployed-version) ([\w.-]+) ([0-9T:-]+Z) (code|full|rollback)", line
        )
        if match:
            stage, version, stamp, mode = match.groups()
            entries.append(
                (int(datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()), stage, version, mode)
            )
    return sorted(entries)


def routine_delay(start, seconds):
    path = Path("/mnt/ssd/openbot-native/config/OpenBot/openbot.db")
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
            rows = db.execute(
                """SELECT round((julianday(t.started_at)-julianday(r.created_at))*86400)
                FROM projection_routine_runs r JOIN projection_deliveries d USING(delivery_id)
                JOIN projection_turns t USING(turn_id)
                WHERE unixepoch(r.created_at)>=? AND unixepoch(r.created_at)<?""",
                (start, start + seconds),
            )
            values = [v for (v,) in rows if v is not None and v >= 0]
        return {"samples": len(values), "max_seconds": max(values, default=None)}
    except sqlite3.Error:
        return {"status": "unavailable"}


def performance(now, root=STATE, target_version=None):
    log = releases(root)
    completed = [e for e in log if e[1] == "deployed-version"]
    if not completed:
        return {"status": "no_successful_release"}
    if target_version is not None:
        matches = [e for e in completed if e[2] == target_version]
        if not matches:
            return {"status": "unknown_release", "version": target_version}
        start, _, version, mode = matches[-1]
    else:
        start, _, version, mode = completed[-1]
    attempts = [t for t, stage, _, _ in log if stage in ("deploy-attempted", "deployed-version") and t > start]
    end = min([now, *attempts])
    data = {
        "version": version,
        "mode": mode,
        "at_unix": start,
        "later_attempt": bool(attempts),
        "available_releases": [e[2] for e in completed[-10:]],
        "windows": {},
    }
    for seconds in (3600, DAY, 7 * DAY):
        name = f"{seconds // 3600}h"
        if end - start < seconds:
            data["windows"][name] = {"status": "interrupted" if attempts else "pending"}
            continue
        # Same weekday and local time; do not compare through an intervening release or failed deploy attempt.
        baseline = start - 7 * DAY
        if any(
            baseline < t < baseline + seconds and stage in ("deployed-version", "deploy-attempted")
            for t, stage, _, _ in log
        ):
            data["windows"][name] = {"status": "mixed_baseline"}
            continue
        report = {
            "routine_delay": {
                "before": routine_delay(baseline, seconds),
                "after": routine_delay(start, seconds),
            }
        }
        step = max(60, seconds // 1440)
        queries = {
            "load": LOAD,
            "dns_ms": DNS,
            "openbot_bytes": MEM,
            "disk_write_Bps": 'sum(rate(node_disk_written_bytes_total{device=~"sd[a-z]|mmcblk[0-9]+"}[5m]))',
        }
        similar = False
        for metric, q in queries.items():
            pair = []
            for anchor in (baseline, start):
                raw_points = series(q, anchor, anchor + seconds - step, step)
                unique_probes = None
                if metric == "dns_ms":
                    probe_stamps = series("pi_gateway_probe_timestamp_seconds", anchor, anchor + seconds - step, step)
                    if probe_stamps:
                        dedup = {}
                        for ts, val in sorted(raw_points.items()):
                            p_at = probe_stamps.get(ts)
                            if val >= 0 and p_at is not None:
                                dedup[int(p_at)] = val
                        if dedup:
                            unique_probes = len(dedup)
                values = sorted(v for v in raw_points.values() if v >= 0)
                value = (
                    (values[math.ceil(len(values) * 0.95) - 1] if metric == "dns_ms" else median(values))
                    if values
                    else None
                )
                entry = {"samples": len(values), "value": round(value, 2) if value is not None else None}
                if unique_probes is not None:
                    entry["unique_probes"] = unique_probes
                pair.append(entry)
            a, b = pair
            valid = min(a["samples"], b["samples"]) >= 0.8 * (seconds // step)
            if metric == "load":
                similar = valid and abs(b["value"] - a["value"]) <= max(0.3, a["value"] * 0.3)
            report[metric] = {
                "before": a,
                "after": b,
                "delta": round(b["value"] - a["value"], 2) if valid and similar else None,
            }
        data["windows"][name] = report
    return data


def trend(values, threshold, *, high_limit=None):
    if len(values) < 14 or any(x is None for x in values[-14:]):
        return {"status": "insufficient", "valid_days": sum(v is not None for v in values)}
    values = values[-14:]
    base = median(values[:8])
    first, second = median(values[8:11]), median(values[11:])
    if first - base >= threshold and second > first:
        status = "rising"
    elif first - base >= threshold and second >= first:
        status = "step_shift"
    elif high_limit is not None and second >= high_limit:
        status = "critical_plateau"
    else:
        status = "stable"
    return {
        "status": status,
        "baseline": round(base, 2),
        "last": round(second, 2),
        "valid_days": 14,
    }


def forecast(now):
    end = now // DAY * DAY
    days = list(range(end - 15 * DAY, end + 1, DAY))

    def daily(q):
        return series(q, days[0], end, DAY)

    result = {}
    for key, metric, expr, threshold, high_limit in [
        ("ssd_percent", SSD, f"median_over_time({SSD}[1d])", 2, 90),
        (
            "low_load_memory_mib",
            MEM,
            f"median_over_time(({MEM} and on() (node_load1 < 1))[1d:5m])/1048576",
            128,
            None,
        ),
        (
            "network_transitions",
            QUALITY,
            f"sum_over_time((({QUALITY} > bool 1) * ({QUALITY} offset 30s == bool 1))[1d:30s])",
            2,
            None,
        ),
    ]:
        counts = daily(f"count_over_time({metric}[1d])")
        points = daily(expr)
        if key == "low_load_memory_mib":
            low = daily(f"count_over_time(({MEM} and on() (node_load1 < 1))[1d:5m])")
        values = [
            points.get(t)
            if counts.get(t, 0) >= 2304 and (key != "low_load_memory_mib" or low.get(t, 0) >= 24)
            else None
            for t in days
        ]
        state = trend(values, threshold, high_limit=high_limit)
        previous = trend(values[:-1], threshold, high_limit=high_limit)["status"]
        state["transition"] = {("stable", "rising"): "opened", ("rising", "stable"): "closed"}.get(
            (previous, state["status"])
        )
        if key == "ssd_percent" and state["status"] == "rising" and state["last"] > state["baseline"]:
            state["days_to_full_if_linear"] = max(
                0, round((100 - state["last"]) * 9 / (state["last"] - state["baseline"]))
            )
        result[key] = state
    return {"through_utc": end, "trends": result}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("blackbox", "performance", "forecast"))
    parser.add_argument("arg", nargs="?")
    args = parser.parse_args()
    current = int(time.time())
    try:
        if args.command == "blackbox":
            report = blackbox(current, int(args.arg) if args.arg is not None else None)
        elif args.command == "performance":
            report = performance(current, target_version=args.arg)
        else:
            report = forecast(current)
    except (OSError, KeyError, ValueError, TypeError):
        raise SystemExit("Measurement unavailable; check VictoriaMetrics and time range") from None
    print(json.dumps(report, ensure_ascii=False))
