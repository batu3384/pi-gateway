#!/usr/bin/env python3
"""Export OpenBot, zram, renderer/provider PSS, turn counts and API latency to Prometheus textfile.

Zero PII: emits only numeric kernel/systemd/process/turn-status aggregates.
"""
import argparse
from datetime import datetime, timezone
import os
import re
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

RENDERER_RE = re.compile(rb"(?:^|[\x00\s])--type=renderer(?=$|[\x00\s])")
ROLE_ORDER = ("main", "renderer", "hermes", "devin", "mcp", "other")


def _read_int(path: Path, default: int = 0) -> int:
    try:
        raw = path.read_text(encoding="utf-8", errors="replace").strip()
        return int(raw) if raw.isdigit() else default
    except OSError:
        return default


def _read_kv(path: Path) -> dict[str, int]:
    out: dict[str, int] = {}
    try:
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[1].isdigit():
                out[parts[0]] = int(parts[1])
    except OSError:
        pass
    return out


def collect_cgroup(unit: str = "openbot.service", cgroup_root: Path = Path("/sys/fs/cgroup/system.slice")) -> dict[str, int]:
    cdir = cgroup_root / unit
    active = 0
    try:
        st = subprocess.run(
            ["systemctl", "is-active", "--quiet", unit],
            check=False,
            timeout=5,
        )
        active = 1 if st.returncode == 0 else 0
    except (OSError, subprocess.SubprocessError):
        active = 1 if cdir.exists() else 0

    mem_events = _read_kv(cdir / "memory.events")
    swap_events = _read_kv(cdir / "memory.swap.events")
    mem_stat = _read_kv(cdir / "memory.stat")
    agents_dir = cdir / "agents"
    agents_events = _read_kv(agents_dir / "memory.events.local") or _read_kv(agents_dir / "memory.events")
    agents_stat = _read_kv(agents_dir / "memory.stat")
    return {
        "active": active,
        "memory_current": _read_int(cdir / "memory.current"),
        "memory_peak": _read_int(cdir / "memory.peak"),
        "memory_high": _read_int(cdir / "memory.high"),
        "memory_max": _read_int(cdir / "memory.max"),
        "swap_current": _read_int(cdir / "memory.swap.current"),
        "swap_max": _read_int(cdir / "memory.swap.max"),
        "main_memory_current": _read_int(cdir / "main/memory.current"),
        "agents_memory_current": _read_int(agents_dir / "memory.current"),
        "agents_memory_peak": _read_int(agents_dir / "memory.peak"),
        "agents_memory_max": _read_int(agents_dir / "memory.max"),
        "agents_swap_current": _read_int(agents_dir / "memory.swap.current"),
        "agents_swap_max": _read_int(agents_dir / "memory.swap.max"),
        "agents_anon": agents_stat.get("anon", 0),
        "agents_file": agents_stat.get("file", 0),
        "agents_shmem": agents_stat.get("shmem", 0),
        "agents_ev_high": agents_events.get("high", 0),
        "agents_ev_max": agents_events.get("max", 0),
        "agents_ev_oom": agents_events.get("oom", 0),
        "agents_ev_oom_kill": agents_events.get("oom_kill", 0),
        "ev_high": mem_events.get("high", 0),
        "ev_max": mem_events.get("max", 0),
        "ev_oom": mem_events.get("oom", 0),
        "ev_oom_kill": mem_events.get("oom_kill", 0),
        "ev_swap_max": swap_events.get("max", 0),
        "ev_swap_fail": swap_events.get("fail", 0),
        "pgmajfault": mem_stat.get("pgmajfault", 0),
    }


def collect_zram(zram_dir: Path = Path("/sys/block/zram0")) -> dict[str, float]:
    out = {
        "orig_bytes": 0.0,
        "compr_bytes": 0.0,
        "mem_total_bytes": 0.0,
        "ratio": 0.0,
    }
    try:
        parts = (zram_dir / "mm_stat").read_text(encoding="utf-8", errors="replace").split()
        if len(parts) >= 3:
            orig = float(int(parts[0]))
            compr = float(int(parts[1]))
            total = float(int(parts[2]))
            out["orig_bytes"] = orig
            out["compr_bytes"] = compr
            out["mem_total_bytes"] = total
            out["ratio"] = (orig / total) if total > 0 else 0.0
    except (OSError, ValueError):
        pass
    return out


def _classify_process(comm: str, raw_cmd: bytes) -> str:
    if comm == "openbot":
        if RENDERER_RE.search(raw_cmd):
            return "renderer"
        if b"--type=" not in raw_cmd:
            return "main"
        return "other"
    if comm == "hermes":
        return "hermes"
    if comm == "devin":
        return "devin"
    low = raw_cmd.lower()
    if b"mcp" in low or comm in ("node", "bunx"):
        return "mcp"
    return "other"


def _proc_pss_swap(pdir: Path) -> tuple[int, int]:
    pss = 0
    swap = 0
    try:
        for line in (pdir / "smaps_rollup").read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("Pss:"):
                parts = line.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    pss = int(parts[1]) * 1024
            elif line.startswith("SwapPss:"):
                parts = line.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    swap = int(parts[1]) * 1024
        return pss, swap
    except OSError:
        pass
    try:
        for line in (pdir / "status").read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("VmRSS:"):
                parts = line.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    pss = int(parts[1]) * 1024
            elif line.startswith("VmSwap:"):
                parts = line.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    swap = int(parts[1]) * 1024
    except OSError:
        pass
    return pss, swap


def collect_processes(unit: str = "openbot.service", proc_root: Path = Path("/proc")) -> dict[str, object]:
    pss_by_role = {r: 0 for r in ROLE_ORDER}
    swap_by_role = {r: 0 for r in ROLE_ORDER}
    count_by_role = {r: 0 for r in ROLE_ORDER}
    max_renderer_pss = 0
    if proc_root.exists():
        for entry in proc_root.iterdir():
            if not entry.name.isdigit():
                continue
            try:
                cg = (entry / "cgroup").read_text(encoding="utf-8", errors="replace")
                if f"/{unit}" not in cg:
                    continue
                comm = (entry / "comm").read_text(encoding="utf-8", errors="replace").strip()
                raw_cmd = (entry / "cmdline").read_bytes()
            except OSError:
                continue
            role = _classify_process(comm, raw_cmd)
            pss, swap = _proc_pss_swap(entry)
            pss_by_role[role] += pss
            swap_by_role[role] += swap
            count_by_role[role] += 1
            if role == "renderer" and pss > max_renderer_pss:
                max_renderer_pss = pss
    return {
        "pss_by_role": pss_by_role,
        "swap_by_role": swap_by_role,
        "count_by_role": count_by_role,
        "max_renderer_pss": max_renderer_pss,
    }


def collect_turns(db_path: Path) -> dict[str, int]:
    counts = {"running": 0, "completed": 0, "failed": 0, "interrupted": 0, "available": 0}
    if not db_path.exists():
        return counts
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0)
        try:
            row = con.execute("select count(*) from projection_turns where completed_at is null").fetchone()
            counts["running"] = int(row[0]) if row else 0
            for status, cnt in con.execute(
                """
                select status, count(*)
                from projection_turns
                where julianday(started_at) between julianday('now', '-24 hours') and julianday('now')
                  and status in ('completed', 'failed', 'interrupted')
                group by status
                """
            ):
                counts[status] = int(cnt)
            counts["available"] = 1
        finally:
            con.close()
    except (sqlite3.Error, OSError):
        pass
    return counts


def _parse_iso_utc(raw: str) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def collect_personal_ops(db_path: Path, now: datetime | None = None) -> dict[str, int]:
    out = {
        "available": 0,
        "open_tasks": 0,
        "pending_deliveries": 0,
        "dead_letter_deliveries": 0,
        "pending_handoffs": 0,
        "dead_letter_handoffs": 0,
        "pending_raw_triage": 0,
        "gmail_ok": 0,
    }
    if not db_path.exists():
        return out
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0)
        try:
            out["open_tasks"] = int(
                con.execute("SELECT count(*) FROM tasks WHERE status NOT IN ('done','cancelled')").fetchone()[0]
            )
            out["pending_deliveries"] = int(
                con.execute("SELECT count(*) FROM reminder_outbox WHERE state='pending'").fetchone()[0]
            )
            out["dead_letter_deliveries"] = int(
                con.execute("SELECT count(*) FROM reminder_outbox WHERE state IN ('failed','dead_letter')").fetchone()[0]
            )
            if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='task_handoffs'").fetchone():
                out["pending_handoffs"] = int(
                    con.execute("SELECT count(*) FROM task_handoffs WHERE state='pending'").fetchone()[0]
                )
                out["dead_letter_handoffs"] = int(
                    con.execute("SELECT count(*) FROM task_handoffs WHERE state IN ('failed','dead_letter')").fetchone()[0]
                )
            out["pending_raw_triage"] = int(
                con.execute("SELECT count(*) FROM mail_ledger WHERE state='raw_synced'").fetchone()[0]
            )
            state = dict(con.execute("SELECT key, value FROM sync_state").fetchall())
            now_dt = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
            sync_mode = state.get("gmail_sync_mode") or "mcp"
            max_age_min = 90 if sync_mode == "api" else 960
            active_prefix = f"gmail_{sync_mode}"
            last_ok = _parse_iso_utc(state.get("gmail_last_ok_at") or state.get(f"{active_prefix}_success") or "")
            has_err = bool(state.get("gmail_last_error") or state.get(f"{active_prefix}_error"))
            fresh = bool(last_ok and 0 <= (now_dt - last_ok).total_seconds() <= max_age_min * 60)
            out["gmail_ok"] = int(fresh and not has_err)
            out["available"] = 1
        finally:
            con.close()
    except (sqlite3.Error, OSError):
        pass
    return out


def collect_watchdog_age(hb_path: Path = Path("/var/lib/pi-gateway/watchdog-heartbeat.txt")) -> int:
    try:
        return max(0, int(time.time() - hb_path.stat().st_mtime))
    except OSError:
        return -1


def probe_api(url_file: Path) -> tuple[int, float]:
    if not url_file.exists():
        return 0, 0.0
    try:
        url = url_file.read_text(encoding="utf-8", errors="replace").strip().rstrip("/")
    except OSError:
        return 0, 0.0
    if not url.startswith("http://127.0.0.1:"):
        return 0, 0.0
    t0 = time.monotonic()
    try:
        with urllib.request.urlopen(url + "/", timeout=3.0) as resp:
            return (1 if resp.status < 500 else 0), (time.monotonic() - t0)
    except urllib.error.HTTPError as exc:
        return (1 if exc.code < 500 else 0), (time.monotonic() - t0)
    except (OSError, urllib.error.URLError):
        return 0, (time.monotonic() - t0)


def render_prometheus(
    cg: dict[str, int],
    zram: dict[str, float],
    procs: dict[str, object],
    turns: dict[str, int],
    api_up: int,
    api_latency: float,
    personal_ops: dict[str, int] | None = None,
    watchdog_age: int | None = None,
) -> str:
    lines = [
        "# HELP pi_openbot_active Whether openbot.service is active (1=yes, 0=no)",
        "# TYPE pi_openbot_active gauge",
        f"pi_openbot_active {cg['active']}",
        "# HELP pi_openbot_memory_bytes OpenBot cgroup memory usage and limits in bytes",
        "# TYPE pi_openbot_memory_bytes gauge",
        f'pi_openbot_memory_bytes{{kind="current"}} {cg["memory_current"]}',
        f'pi_openbot_memory_bytes{{kind="peak"}} {cg["memory_peak"]}',
        f'pi_openbot_memory_bytes{{kind="high"}} {cg["memory_high"]}',
        f'pi_openbot_memory_bytes{{kind="max"}} {cg["memory_max"]}',
        f'pi_openbot_memory_bytes{{kind="main"}} {cg["main_memory_current"]}',
        f'pi_openbot_memory_bytes{{kind="agents"}} {cg["agents_memory_current"]}',
        "# HELP pi_openbot_agents_memory_bytes OpenBot agents sub-cgroup memory usage, limit and breakdown",
        "# TYPE pi_openbot_agents_memory_bytes gauge",
        f'pi_openbot_agents_memory_bytes{{kind="current"}} {cg["agents_memory_current"]}',
        f'pi_openbot_agents_memory_bytes{{kind="peak"}} {cg.get("agents_memory_peak", 0)}',
        f'pi_openbot_agents_memory_bytes{{kind="max"}} {cg.get("agents_memory_max", 0)}',
        f'pi_openbot_agents_memory_bytes{{kind="anon"}} {cg.get("agents_anon", 0)}',
        f'pi_openbot_agents_memory_bytes{{kind="file"}} {cg.get("agents_file", 0)}',
        f'pi_openbot_agents_memory_bytes{{kind="shmem"}} {cg.get("agents_shmem", 0)}',
        "# HELP pi_openbot_agents_swap_bytes OpenBot agents sub-cgroup swap usage and limit",
        "# TYPE pi_openbot_agents_swap_bytes gauge",
        f'pi_openbot_agents_swap_bytes{{kind="current"}} {cg.get("agents_swap_current", 0)}',
        f'pi_openbot_agents_swap_bytes{{kind="max"}} {cg.get("agents_swap_max", 0)}',
        "# HELP pi_openbot_agents_cgroup_events_total OpenBot agents sub-cgroup local memory events",
        "# TYPE pi_openbot_agents_cgroup_events_total counter",
        f'pi_openbot_agents_cgroup_events_total{{event="high"}} {cg.get("agents_ev_high", 0)}',
        f'pi_openbot_agents_cgroup_events_total{{event="max"}} {cg.get("agents_ev_max", 0)}',
        f'pi_openbot_agents_cgroup_events_total{{event="oom"}} {cg.get("agents_ev_oom", 0)}',
        f'pi_openbot_agents_cgroup_events_total{{event="oom_kill"}} {cg.get("agents_ev_oom_kill", 0)}',
        "# HELP pi_openbot_swap_bytes OpenBot cgroup swap usage and limit in bytes",
        "# TYPE pi_openbot_swap_bytes gauge",
        f'pi_openbot_swap_bytes{{kind="current"}} {cg["swap_current"]}',
        f'pi_openbot_swap_bytes{{kind="max"}} {cg["swap_max"]}',
        "# HELP pi_openbot_cgroup_events_total Cumulative OpenBot cgroup memory/swap pressure events",
        "# TYPE pi_openbot_cgroup_events_total counter",
        f'pi_openbot_cgroup_events_total{{event="high"}} {cg["ev_high"]}',
        f'pi_openbot_cgroup_events_total{{event="max"}} {cg["ev_max"]}',
        f'pi_openbot_cgroup_events_total{{event="oom"}} {cg["ev_oom"]}',
        f'pi_openbot_cgroup_events_total{{event="oom_kill"}} {cg["ev_oom_kill"]}',
        f'pi_openbot_cgroup_events_total{{event="swap_max"}} {cg["ev_swap_max"]}',
        f'pi_openbot_cgroup_events_total{{event="swap_fail"}} {cg["ev_swap_fail"]}',
        "# HELP pi_openbot_pgmajfault_total Cumulative major page faults inside openbot.service",
        "# TYPE pi_openbot_pgmajfault_total counter",
        f"pi_openbot_pgmajfault_total {cg['pgmajfault']}",
        "# HELP pi_zram_bytes Host zram0 uncompressed, compressed, and allocated RAM bytes",
        "# TYPE pi_zram_bytes gauge",
        f'pi_zram_bytes{{kind="orig"}} {int(zram["orig_bytes"])}',
        f'pi_zram_bytes{{kind="compr"}} {int(zram["compr_bytes"])}',
        f'pi_zram_bytes{{kind="mem_total"}} {int(zram["mem_total_bytes"])}',
        "# HELP pi_zram_compression_ratio Effective zram0 compression ratio (orig / mem_total)",
        "# TYPE pi_zram_compression_ratio gauge",
        f"pi_zram_compression_ratio {zram['ratio']:.3f}",
        "# HELP pi_openbot_proc_pss_bytes Aggregated PSS bytes inside openbot.service by process role",
        "# TYPE pi_openbot_proc_pss_bytes gauge",
    ]
    pss_by_role = procs["pss_by_role"]
    swap_by_role = procs["swap_by_role"]
    count_by_role = procs["count_by_role"]
    for role in ROLE_ORDER:
        lines.append(f'pi_openbot_proc_pss_bytes{{role="{role}"}} {pss_by_role[role]}')
    lines.extend(
        [
            "# HELP pi_openbot_proc_swap_bytes Aggregated SwapPss bytes inside openbot.service by process role",
            "# TYPE pi_openbot_proc_swap_bytes gauge",
        ]
    )
    for role in ROLE_ORDER:
        lines.append(f'pi_openbot_proc_swap_bytes{{role="{role}"}} {swap_by_role[role]}')
    lines.extend(
        [
            "# HELP pi_openbot_proc_count Process count inside openbot.service by role",
            "# TYPE pi_openbot_proc_count gauge",
        ]
    )
    for role in ROLE_ORDER:
        lines.append(f'pi_openbot_proc_count{{role="{role}"}} {count_by_role[role]}')
    lines.extend(
        [
            "# HELP pi_openbot_renderer_max_pss_bytes Largest single Chromium renderer PSS in bytes",
            "# TYPE pi_openbot_renderer_max_pss_bytes gauge",
            f"pi_openbot_renderer_max_pss_bytes {procs['max_renderer_pss']}",
            "# HELP pi_openbot_turns_24h OpenBot turn counts (running current; completed/failed/interrupted 24h)",
            "# TYPE pi_openbot_turns_24h gauge",
        ]
    )
    lines.append(f'pi_openbot_turns_available {turns["available"]}')
    if turns["available"]:
        for status in ("running", "completed", "failed", "interrupted"):
            lines.append(f'pi_openbot_turns_24h{{status="{status}"}} {turns[status]}')
    lines.extend(
        [
            "# HELP pi_openbot_api_up Whether local OpenBot HTTP automation endpoint responds (<500)",
            "# TYPE pi_openbot_api_up gauge",
            f"pi_openbot_api_up {api_up}",
            "# HELP pi_openbot_api_latency_seconds Local OpenBot HTTP endpoint response latency in seconds",
            "# TYPE pi_openbot_api_latency_seconds gauge",
            f"pi_openbot_api_latency_seconds {api_latency:.6f}",
        ]
    )
    if personal_ops is not None:
        lines.extend(
            [
                "# HELP pi_personal_ops_available Whether personal-ops.db was readable (1=yes, 0=no)",
                "# TYPE pi_personal_ops_available gauge",
                f"pi_personal_ops_available {personal_ops['available']}",
            ]
        )
        if personal_ops["available"]:
            lines.extend(
                [
                    "# HELP pi_personal_ops_open_tasks Open Personal Ops tasks",
                    "# TYPE pi_personal_ops_open_tasks gauge",
                    f"pi_personal_ops_open_tasks {personal_ops['open_tasks']}",
                    "# HELP pi_personal_ops_pending_deliveries Pending Personal Ops reminder deliveries",
                    "# TYPE pi_personal_ops_pending_deliveries gauge",
                    f"pi_personal_ops_pending_deliveries {personal_ops['pending_deliveries']}",
                    "# HELP pi_personal_ops_dead_letter_deliveries Permanently failed reminder deliveries needing inspection",
                    "# TYPE pi_personal_ops_dead_letter_deliveries gauge",
                    f"pi_personal_ops_dead_letter_deliveries {personal_ops.get('dead_letter_deliveries', 0)}",
                    "# HELP pi_personal_ops_pending_handoffs Pending event-driven career handoffs",
                    "# TYPE pi_personal_ops_pending_handoffs gauge",
                    f"pi_personal_ops_pending_handoffs {personal_ops['pending_handoffs']}",
                    "# HELP pi_personal_ops_dead_letter_handoffs Permanently failed career handoffs needing inspection",
                    "# TYPE pi_personal_ops_dead_letter_handoffs gauge",
                    f"pi_personal_ops_dead_letter_handoffs {personal_ops.get('dead_letter_handoffs', 0)}",
                    "# HELP pi_personal_ops_pending_raw_triage Raw synced emails awaiting Iron triage",
                    "# TYPE pi_personal_ops_pending_raw_triage gauge",
                    f"pi_personal_ops_pending_raw_triage {personal_ops['pending_raw_triage']}",
                    "# HELP pi_personal_ops_gmail_ok Whether Gmail sync has a fresh, error-free last run (1=yes, 0=no)",
                    "# TYPE pi_personal_ops_gmail_ok gauge",
                    f"pi_personal_ops_gmail_ok {personal_ops['gmail_ok']}",
                ]
            )
    if watchdog_age is not None:
        lines.extend(
            [
                "# HELP pi_openbot_watchdog_heartbeat_age_seconds Age in seconds of last watchdog heartbeat (-1 missing)",
                "# TYPE pi_openbot_watchdog_heartbeat_age_seconds gauge",
                f"pi_openbot_watchdog_heartbeat_age_seconds {watchdog_age}",
            ]
        )
    return "\n".join(lines) + "\n"


def write_atomic(out_path: Path, text: str) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_name(f".{out_path.name}.tmp.{os.getpid()}")
    tmp.write_text(text, encoding="utf-8")
    os.chmod(tmp, 0o644)
    os.replace(tmp, out_path)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Export OpenBot and zram metrics to Prometheus textfile")
    ap.add_argument("--out", default="/var/lib/pi-gateway/metrics/pi_gateway_openbot.prom")
    ap.add_argument("--unit", default="openbot.service")
    ap.add_argument("--db", default="/mnt/ssd/openbot-native/config/OpenBot/openbot.db")
    ap.add_argument("--personal-ops-db", default="/mnt/ssd/openbot-native/OpenBot/Shared/Data/personal-ops.db")
    ap.add_argument("--url-file", default="/mnt/ssd/openbot-native/config/OpenBot/automation/url")
    ap.add_argument("--stdout", action="store_true")
    args = ap.parse_args(argv)

    cg = collect_cgroup(args.unit)
    zram = collect_zram()
    procs = collect_processes(args.unit)
    turns = collect_turns(Path(args.db))
    personal_ops = collect_personal_ops(Path(args.personal_ops_db))
    watchdog_age = collect_watchdog_age()
    api_up, api_latency = probe_api(Path(args.url_file))
    text = render_prometheus(
        cg, zram, procs, turns, api_up, api_latency, personal_ops=personal_ops, watchdog_age=watchdog_age
    )

    if args.stdout:
        sys.stdout.write(text)
    else:
        write_atomic(Path(args.out), text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
