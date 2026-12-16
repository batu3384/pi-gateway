#!/usr/bin/env python3
"""Observe and optionally reclaim persistently bloated OpenBot Chromium renderer processes.

Fixes Electron/Chromium space-delimited /proc/<pid>/cmdline matching, measures PSS
when smaps_rollup is readable (falling back to VmRSS), and defaults to observe-only
mode so active agent work is never disrupted automatically unless --reclaim is passed.
"""
import argparse
import json
import os
import re
import signal
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

MIB = 1024 * 1024
RENDERER_RE = re.compile(rb"(?:^|[\x00\s])--type=renderer(?=$|[\x00\s])")


def read_cgroup_memory(unit: str = "openbot.service") -> tuple[int, int]:
    """Return (memory_current_bytes, swap_current_bytes) for unit via systemd."""
    out = subprocess.check_output(
        [
            "systemctl",
            "show",
            unit,
            "-p",
            "ActiveState",
            "-p",
            "MemoryCurrent",
            "-p",
            "MemorySwapCurrent",
        ],
        text=True,
        timeout=5,
    )
    kv = {}
    for line in out.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            kv[k.strip()] = v.strip()
    if kv.get("ActiveState") != "active":
        return 0, 0

    def _parse(val: str) -> int:
        return int(val) if val.isdigit() else 0

    return _parse(kv.get("MemoryCurrent", "0")), _parse(kv.get("MemorySwapCurrent", "0"))


def _read_mem_bytes(pdir: Path) -> int:
    """Prefer PSS from smaps_rollup; fall back to VmRSS from status."""
    try:
        for line in (pdir / "smaps_rollup").read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("Pss:"):
                parts = line.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    return int(parts[1]) * 1024
    except OSError:
        pass
    try:
        for line in (pdir / "status").read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("VmRSS:"):
                parts = line.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    return int(parts[1]) * 1024
    except OSError:
        pass
    return 0


def _read_starttime(pdir: Path) -> str:
    """Return process start-time jiffies field (field 22 of /proc/<pid>/stat) to guard against PID reuse."""
    try:
        stat_txt = (pdir / "stat").read_text(encoding="utf-8", errors="replace")
        rparen = stat_txt.rfind(")")
        if rparen == -1:
            return ""
        fields = stat_txt[rparen + 2 :].split()
        return fields[19] if len(fields) > 19 else ""
    except OSError:
        return ""


def is_openbot_renderer(pid: int, proc_root: Path = Path("/proc"), unit: str = "openbot.service") -> tuple[bool, int, str]:
    """Return (is_target_renderer, mem_bytes, starttime) for pid."""
    pdir = proc_root / str(pid)
    try:
        comm = (pdir / "comm").read_text(encoding="utf-8", errors="replace").strip()
        if comm != "openbot":
            return False, 0, ""
        cgroup = (pdir / "cgroup").read_text(encoding="utf-8", errors="replace")
        if f"/{unit}" not in cgroup:
            return False, 0, ""
        raw_cmd = (pdir / "cmdline").read_bytes()
        if not RENDERER_RE.search(raw_cmd):
            return False, 0, ""
        return True, _read_mem_bytes(pdir), _read_starttime(pdir)
    except OSError:
        return False, 0, ""


def scan_renderers(proc_root: Path = Path("/proc"), unit: str = "openbot.service") -> list[tuple[int, int, str]]:
    """Return list of (pid, mem_bytes, starttime) sorted by descending memory."""
    found: list[tuple[int, int, str]] = []
    if not proc_root.exists():
        return found
    for entry in proc_root.iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        ok, mem_b, start = is_openbot_renderer(pid, proc_root=proc_root, unit=unit)
        if ok:
            found.append((pid, mem_b, start))
    found.sort(key=lambda item: item[1], reverse=True)
    return found


def has_active_turns(db_path: Path | None) -> bool | None:
    """Return True if any OpenBot turn is currently open, False if none, None if unreadable."""
    if not db_path or not db_path.exists():
        return None
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0)
        try:
            row = con.execute("select count(*) from projection_turns where completed_at is null").fetchone()
            return bool(row and int(row[0]) > 0)
        finally:
            con.close()
    except (sqlite3.Error, OSError):
        return None


def select_victim(
    mem_bytes: int,
    swap_bytes: int,
    sample1: list[tuple[int, int, str]],
    sample2: list[tuple[int, int, str]],
    pressure_mem_bytes: int,
    pressure_swap_bytes: int,
    rss_threshold_bytes: int,
    active_turns: bool | None = False,
) -> tuple[int, int, str] | None:
    """Choose at most one persistently bloated renderer under cgroup pressure when no turn is active."""
    if active_turns is not False:
        return None
    under_pressure = (mem_bytes >= pressure_mem_bytes) or (swap_bytes >= pressure_swap_bytes)
    if not under_pressure:
        return None
    over1 = {(pid, start) for pid, mem_b, start in sample1 if mem_b >= rss_threshold_bytes}
    if not over1:
        return None
    persisted = [
        (pid, mem_b, start)
        for pid, mem_b, start in sample2
        if (pid, start) in over1 and mem_b >= rss_threshold_bytes
    ]
    if not persisted:
        return None
    persisted.sort(key=lambda item: item[1], reverse=True)
    return persisted[0]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Observe/guard bloated OpenBot Chromium renderer tabs")
    ap.add_argument("--unit", default="openbot.service")
    ap.add_argument("--db", default="/mnt/ssd/openbot-native/config/OpenBot/openbot.db")
    ap.add_argument("--pressure-mem-mb", type=int, default=2100)
    ap.add_argument("--pressure-swap-mb", type=int, default=640)
    ap.add_argument("--rss-threshold-mb", type=int, default=800)
    ap.add_argument("--confirm-delay-sec", type=float, default=10.0)
    ap.add_argument("--reclaim", action="store_true", help="Send SIGTERM to verified bloated renderer when idle")
    ap.add_argument("--dry-run", action="store_true", help="Alias for observe-only (default)")
    ap.add_argument("--json", action="store_true", help="Emit JSON summary")
    args = ap.parse_args(argv)

    mem_b, swap_b = read_cgroup_memory(args.unit)
    p_mem = args.pressure_mem_mb * MIB
    p_swap = args.pressure_swap_mb * MIB
    rss_thr = args.rss_threshold_mb * MIB

    s1 = scan_renderers(unit=args.unit)
    under_pressure = (mem_b >= p_mem) or (swap_b >= p_swap)
    active = has_active_turns(Path(args.db))

    summary = {
        "mode": "reclaim" if (args.reclaim and not args.dry_run) else "observe",
        "cgroup_mem_mib": mem_b // MIB,
        "cgroup_swap_mib": swap_b // MIB,
        "under_pressure": under_pressure,
        "active_turns": active,
        "renderer_count": len(s1),
        "max_renderer_mib": (s1[0][1] // MIB) if s1 else 0,
        "bloated_pids": [pid for pid, mem_b_i, _ in s1 if mem_b_i >= rss_thr],
        "action": "none",
    }

    if not under_pressure or not summary["bloated_pids"]:
        if args.json:
            print(json.dumps(summary))
        return 0

    if not args.reclaim or args.dry_run:
        summary["action"] = "observed_pressure"
        if args.json:
            print(json.dumps(summary))
        else:
            print(
                f"[openbot-renderer-guard] observe pressure mem={summary['cgroup_mem_mib']}MiB "
                f"swap={summary['cgroup_swap_mib']}MiB renderers={summary['renderer_count']} "
                f"max={summary['max_renderer_mib']}MiB active_turns={active}"
            )
        return 0

    if active is not False:
        summary["action"] = "skipped_active_or_unknown_turns"
        if args.json:
            print(json.dumps(summary))
        else:
            print(
                f"[openbot-renderer-guard] skip reclaim: active_turns={active} "
                f"max_renderer={summary['max_renderer_mib']}MiB"
            )
        return 0

    if args.confirm_delay_sec > 0:
        time.sleep(args.confirm_delay_sec)

    mem_b2, swap_b2 = read_cgroup_memory(args.unit)
    s2 = scan_renderers(unit=args.unit)
    active2 = has_active_turns(Path(args.db))
    victim = select_victim(mem_b2, swap_b2, s1, s2, p_mem, p_swap, rss_thr, active_turns=active2)
    if not victim:
        if args.json:
            print(json.dumps(summary))
        return 0

    pid, rss, _ = victim
    summary["action"] = f"sigterm:{pid}"
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        summary["action"] = "gone"
    if args.json:
        print(json.dumps(summary))
    else:
        print(
            f"[openbot-renderer-guard] reclaim pressure mem={mem_b2 // MIB}MiB swap={swap_b2 // MIB}MiB "
            f"renderer pid={pid} mem={rss // MIB}MiB -> {summary['action']}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
