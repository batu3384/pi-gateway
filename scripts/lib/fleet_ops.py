#!/usr/bin/env python3
"""Read-only, zero-PII full-system operations & OpenBot fleet telemetry for Jarvis.

Powers `pi-gateway-ops report <overview|fleet|routines|providers|automation|resources|services|incidents|deliveries|security|spider|dijitaluni|audit>`.
"""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import tempfile
import time
from typing import Any
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Istanbul")

DEFAULT_DATA_ROOT = Path(os.environ.get("OPENBOT_DATA_ROOT", "/mnt/ssd/openbot-native"))
DEFAULT_STATE_DIR = Path(os.environ.get("OPENBOT_STATE_DIR", str(DEFAULT_DATA_ROOT / "config/OpenBot")))
DEFAULT_OPENBOT_DB = DEFAULT_STATE_DIR / "openbot.db"
DEFAULT_PERSONAL_OPS_DB = Path(
    os.environ.get("PERSONAL_OPS_DB", str(DEFAULT_DATA_ROOT / "OpenBot/Shared/Data/personal-ops.db"))
)
DEFAULT_SPIDER_DB = DEFAULT_DATA_ROOT / "fleet/spider/basvurular/spider.db"
DEFAULT_GATEWAY_STATE = Path(os.environ.get("PI_GATEWAY_STATE_JSON", "/var/lib/pi-gateway/public/state.json"))
DEFAULT_OUTBOX_DIR = Path(os.environ.get("NOTIFY_OUTBOX_DIR", "/var/lib/pi-gateway/notify/outbox"))
DEFAULT_REMOTE_DIR = Path(os.environ.get("REMOTE_DIR", "/home/batu/pi-gateway"))

USER_AGENTS = ("Iron", "Spider", "DijitalÜni", "Jarvis", "Falcon", "Cipher", "Ultron")
SHARED_OWNERS = {
    "system_health.md": "Jarvis",
    "tech_radar.md": "Falcon",
    "career_pipeline.md": "Spider",
    "weekly_plan.md": "Iron",
    "english_log.md": "Cipher",
    "culture_library.md": "Ultron",
    "user_profile.md": "operator",
}


def _ro_connect(path: Path) -> sqlite3.Connection | None:
    if not path.is_file():
        return None
    con = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=3.0)
    con.row_factory = sqlite3.Row
    return con


def _read_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def _run_cmd(argv: list[str], timeout: int = 8) -> tuple[int, str]:
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)
        return p.returncode, (p.stdout or "").strip()
    except (OSError, subprocess.SubprocessError):
        return 1, ""


def _fmt_ts_local(ts: str | None) -> str:
    if not ts:
        return "-"
    raw = str(ts).strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(TZ).strftime("%m-%d %H:%M")
    except ValueError:
        return raw[:16]


def _parse_iso_age_h(ts: str | None, now_dt: datetime) -> float | None:
    if not ts:
        return None
    raw = str(ts).strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return round(max(0.0, (now_dt - dt.astimezone(timezone.utc)).total_seconds() / 3600.0), 1)
    except ValueError:
        return None


def _spider_actionable_addresses(con: sqlite3.Connection, retry_days: int = 7, now_ts: float | None = None) -> tuple[int, int]:
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    firma_cols = {r[1] for r in con.execute("PRAGMA table_info(firma)")} if "firma" in tables else set()
    extra = ""
    params: list[object] = []
    if "adres" in firma_cols:
        extra += " AND i.sirket NOT IN (SELECT ad FROM firma WHERE adres IS NOT NULL AND trim(adres) != '')"
    if "adres_guven" in firma_cols:
        extra += " AND i.sirket NOT IN (SELECT ad FROM firma WHERE adres_guven IN ('yetersiz', 'kapatildi'))"
    if "adres_deneme" in tables:
        cutoff = (time.time() if now_ts is None else now_ts) - max(1, retry_days) * 86400
        extra += (
            " AND i.sirket NOT IN (SELECT ad FROM adres_deneme WHERE durum = 'kapatildi')"
            " AND i.sirket NOT IN (SELECT ad FROM adres_deneme WHERE durum = 'bulunamadi' AND son_deneme > ?)"
        )
        params.append(cutoff)
    row = con.execute(
        f"""SELECT COUNT(DISTINCT i.sirket), COUNT(*) FROM ilan i
            JOIN (SELECT DISTINCT ilan_id, platform FROM basvuru) b
              ON b.ilan_id = i.ilan_id AND b.platform = i.platform
            WHERE i.sirket IS NOT NULL AND trim(i.sirket) != ''
              AND (i.konum_acik IS NULL OR trim(i.konum_acik) = '')
              {extra}""",
        params,
    ).fetchone()
    return int(row[0]), int(row[1])


def _instruction_parity(con: sqlite3.Connection) -> list[dict[str, Any]]:
    cols = {r[1] for r in con.execute("PRAGMA table_info(orchestration_events)")}
    if "payload_json" not in cols:
        return []
    drifted: list[dict[str, Any]] = []
    rows = con.execute(
        """SELECT r.routine_id, r.name, r.instruction, json_extract(a.agent_json, '$.name') AS agent
           FROM projection_agent_routines r
           LEFT JOIN projection_agents a USING(agent_id)
           WHERE r.active = 1"""
    ).fetchall()
    for row in rows:
        ev_rows = con.execute(
            """SELECT payload_json FROM orchestration_events
               WHERE aggregate_id = ? AND event_type IN ('routine.created', 'routine.updated')
               ORDER BY sequence""",
            (row["routine_id"],),
        ).fetchall()
        latest = None
        for (blob,) in ev_rows:
            try:
                payload = json.loads(blob or "{}")
            except ValueError:
                continue
            if "instruction" in payload:
                latest = payload["instruction"]
        if latest is not None and latest != row["instruction"]:
            drifted.append({
                "agent": row["agent"] or "unknown",
                "name": row["name"],
                "event_len": len(latest),
                "projection_len": len(row["instruction"] or ""),
            })
    return drifted


def collect_fleet(
    openbot_db: Path = DEFAULT_OPENBOT_DB,
    personal_ops_db: Path = DEFAULT_PERSONAL_OPS_DB,
    spider_db: Path = DEFAULT_SPIDER_DB,
    data_root: Path = DEFAULT_DATA_ROOT,
) -> dict[str, Any]:
    now_dt = datetime.now(timezone.utc)
    agents: dict[str, dict[str, Any]] = {}
    con = _ro_connect(openbot_db)
    if con is not None:
        with closing(con):
            for row in con.execute("SELECT agent_id, agent_json FROM projection_agents"):
                aj = json.loads(row["agent_json"])
                name = aj.get("name") or ""
                if name not in USER_AGENTS:
                    continue
                aid = row["agent_id"]
                active_r = con.execute(
                    "SELECT count(*) FROM projection_agent_routines WHERE agent_id=? AND active=1", (aid,)
                ).fetchone()[0]
                stats_7d = dict(
                    con.execute(
                        """SELECT status, count(*) FROM projection_routine_runs
                           WHERE agent_id=? AND datetime(created_at)>=datetime('now','-7 days')
                           GROUP BY status""",
                        (aid,),
                    ).fetchall()
                )
                last_ok = con.execute(
                    """SELECT max(created_at) FROM projection_routine_runs
                       WHERE agent_id=? AND status='succeeded'""",
                    (aid,),
                ).fetchone()[0]
                last_del = con.execute(
                    """SELECT max(created_at) FROM projection_deliveries
                       WHERE recipient_agent_id=? AND status='completed'""",
                    (aid,),
                ).fetchone()[0]
                agents[name] = {
                    "active_routines": int(active_r),
                    "runs_7d_ok": int(stats_7d.get("succeeded", 0)),
                    "runs_7d_fail": int(stats_7d.get("failed", 0)),
                    "runs_7d_interrupted": int(stats_7d.get("interrupted", 0)),
                    "last_ok_at": last_ok or last_del,
                    "pending": "",
                    "status": "duraklatıldı" if active_r == 0 else "sağlıklı",
                }
            # Cipher unanswered count
            if "Cipher" in agents:
                row_c = con.execute(
                    "SELECT json_extract(agent_json,'$.threadId') FROM projection_agents WHERE json_extract(agent_json,'$.name')='Cipher'"
                ).fetchone()
                tid = row_c[0] if row_c else None
                if tid:
                    last_u = con.execute(
                        "SELECT max(created_at) FROM projection_thread_messages WHERE thread_id=? AND author='user' AND item_type IS NULL",
                        (tid,),
                    ).fetchone()[0]
                    q_u = "SELECT count(*) FROM projection_thread_messages WHERE thread_id=? AND author='assistant' AND item_type='final_answer'"
                    unans = con.execute(q_u + (" AND created_at>?" if last_u else ""), (tid, last_u) if last_u else (tid,)).fetchone()[0]
                    if unans > 0:
                        agents["Cipher"]["status"] = "beklemede"
                        agents["Cipher"]["pending"] = f"{unans} yanıtsız alıştırma"

    po_con = _ro_connect(personal_ops_db)
    recent_runs: list[dict[str, Any]] = []
    if po_con is not None:
        with closing(po_con):
            open_tasks = dict(
                po_con.execute(
                    "SELECT owner_agent, count(*) FROM tasks WHERE status NOT IN ('done','cancelled') GROUP BY owner_agent"
                ).fetchall()
            )
            if "Iron" in agents:
                agents["Iron"]["pending"] = f"{open_tasks.get('iron', 0)} açık görev"
            du_at = po_con.execute("SELECT value FROM sync_state WHERE key='obs_dijitaluni_at'").fetchone()
            du_st = po_con.execute("SELECT value FROM sync_state WHERE key='obs_dijitaluni_status'").fetchone()
            if "DijitalÜni" in agents:
                age_h = _parse_iso_age_h(du_at[0] if du_at else None, now_dt)
                agents["DijitalÜni"]["status"] = "beklemede"
                agents["DijitalÜni"]["pending"] = (
                    f"ders dışı (son gözlem {age_h}s, {du_st[0] if du_st else '?'})" if age_h is not None else "gözlem kaydı yok"
                )
            if po_con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='execution_runs'").fetchone():
                recent_runs = [
                    dict(r)
                    for r in po_con.execute("SELECT agent, workflow, status, items_verified, items_pending, updated_at FROM execution_runs ORDER BY updated_at DESC LIMIT 8")
                ]

    sp_con = _ro_connect(spider_db)
    if sp_con is not None and "Spider" in agents:
        with closing(sp_con):
            tables = {r[0] for r in sp_con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            q_pend = (
                sp_con.execute("SELECT count(*) FROM tarama_kuyrugu WHERE durum='bekliyor'").fetchone()[0]
                if "tarama_kuyrugu" in tables
                else 0
            )
            addr_co, _ = _spider_actionable_addresses(sp_con)
            agents["Spider"]["pending"] = f"{q_pend} detay kuyruğu, {addr_co} adres adayı"

    for name, info in agents.items():
        if info["runs_7d_fail"] > 0 or info["runs_7d_interrupted"] > 0:
            if name != "Ultron":
                info["status"] = "incelenmeli"

    shared_dir = data_root / "OpenBot/Shared"
    shared: dict[str, dict[str, Any]] = {}
    for fname, owner in SHARED_OWNERS.items():
        p = shared_dir / fname
        if p.is_file():
            st = p.stat()
            shared[fname] = {
                "owner": owner,
                "bytes": st.st_size,
                "age_h": round(max(0.0, (time.time() - st.st_mtime) / 3600.0), 1),
            }
        else:
            shared[fname] = {"owner": owner, "bytes": 0, "age_h": None}

    return {"generated_at": now_dt.isoformat(timespec="seconds"), "agents": agents, "shared": shared, "recent_runs": recent_runs}


def collect_routines(openbot_db: Path = DEFAULT_OPENBOT_DB) -> dict[str, Any]:
    con = _ro_connect(openbot_db)
    if con is None:
        return {"error": "openbot.db okunamadı"}
    with closing(con):
        parity = _instruction_parity(con)
        rows = con.execute(
            """SELECT r.routine_id, r.name, r.active, r.check_script,
                      json_extract(a.agent_json, '$.name') AS agent,
                      t.schedule_json, t.next_run_at,
                      (SELECT status FROM projection_routine_runs rr
                       WHERE rr.routine_id=r.routine_id ORDER BY created_at DESC LIMIT 1) AS last_status,
                      (SELECT max(round((julianday(tu.started_at)-julianday(rr.created_at))*86400))
                       FROM projection_routine_runs rr
                       JOIN projection_deliveries d USING(delivery_id)
                       JOIN projection_turns tu USING(turn_id)
                       WHERE rr.routine_id=r.routine_id
                         AND datetime(rr.created_at)>=datetime('now','-7 days')) AS max_lag_sec
               FROM projection_agent_routines r
               LEFT JOIN projection_agents a USING(agent_id)
               LEFT JOIN projection_routine_triggers t USING(routine_id)
               WHERE r.active = 1
                  OR r.name IN ('Heimdall olayları', 'İstatistik canlı ders takibi')
                  OR EXISTS (
                      SELECT 1 FROM projection_routine_runs rr
                      WHERE rr.routine_id=r.routine_id AND rr.status='failed'
                        AND datetime(rr.created_at)>=datetime('now','-7 days')
                  )
               ORDER BY r.active DESC, agent, r.name"""
        ).fetchall()
        items = []
        for r in rows:
            sched = {}
            try:
                sched = json.loads(r["schedule_json"] or "{}")
            except ValueError:
                pass
            items.append({
                "agent": r["agent"] or "?",
                "name": r["name"],
                "active": bool(r["active"]),
                "schedule": sched.get("expression") or sched.get("time") or sched.get("kind") or "-",
                "next_run": _fmt_ts_local(r["next_run_at"]),
                "last_status": r["last_status"] or "-",
                "max_lag_sec": int(r["max_lag_sec"]) if r["max_lag_sec"] is not None else 0,
                "has_check": bool(r["check_script"]),
            })
        dups = con.execute(
            "SELECT count(*) FROM (SELECT agent_id, name FROM projection_agent_routines WHERE active=1 GROUP BY agent_id, name HAVING count(*)>1)"
        ).fetchone()[0]
        overdue = con.execute(
            """SELECT count(*) FROM projection_agent_routines r
               LEFT JOIN projection_routine_triggers t USING(routine_id)
               WHERE r.active=1 AND (datetime(t.next_run_at) IS NULL OR datetime(t.next_run_at)<datetime('now','-10 minutes'))"""
        ).fetchone()[0]
    return {
        "active_count": sum(1 for i in items if i["active"]),
        "duplicates": int(dups),
        "overdue": int(overdue),
        "instruction_drift": parity,
        "routines": items,
    }


def collect_providers(openbot_db: Path = DEFAULT_OPENBOT_DB) -> dict[str, Any]:
    con = _ro_connect(openbot_db)
    by_agent: dict[str, dict[str, Any]] = {}
    if con is not None:
        with closing(con):
            for row in con.execute(
                """SELECT json_extract(a.agent_json, '$.name') AS agent,
                          u.provider, u.model, u.tokens_json, u.estimated_cost_usd
                   FROM agent_usage_records u
                   JOIN projection_agents a USING(agent_id)
                   WHERE datetime(u.occurred_at)>=datetime('now','-7 days')"""
            ):
                name = row["agent"] or "unknown"
                bucket = by_agent.setdefault(name, {
                    "records": 0, "input_tokens": 0, "output_tokens": 0, "cache_tokens": 0,
                    "cost_usd": 0.0, "providers": set(), "models": set(),
                })
                bucket["records"] += 1
                if row["provider"]:
                    bucket["providers"].add(row["provider"])
                if row["model"]:
                    bucket["models"].add(row["model"])
                if row["estimated_cost_usd"] is not None:
                    bucket["cost_usd"] += float(row["estimated_cost_usd"])
                try:
                    tok = json.loads(row["tokens_json"] or "{}")
                    if isinstance(tok, dict):
                        bucket["input_tokens"] += int(
                            tok.get("uncachedInput") or tok.get("input") or tok.get("inputTokens") or tok.get("prompt_tokens") or 0
                        )
                        bucket["output_tokens"] += int(
                            tok.get("output") or tok.get("outputTokens") or tok.get("completion_tokens") or 0
                        )
                        bucket["cache_tokens"] += int(
                            (tok.get("cachedInput") or tok.get("cacheRead") or tok.get("cache_read_input_tokens") or tok.get("cached") or 0)
                            + (tok.get("cacheCreation") or 0)
                        )
                except (ValueError, TypeError):
                    pass
            for b in by_agent.values():
                b["providers"] = sorted(b["providers"])
                b["models"] = sorted(b["models"])
                b["cost_usd"] = round(b["cost_usd"], 4)
            deliv_fail = dict(
                con.execute(
                    """SELECT json_extract(a.agent_json,'$.name'), count(*)
                       FROM projection_deliveries d
                       JOIN projection_agents a ON a.agent_id=d.recipient_agent_id
                       WHERE d.status IN ('failed','interrupted')
                         AND datetime(d.created_at)>=datetime('now','-7 days')
                       GROUP BY 1"""
                ).fetchall()
            )
    else:
        deliv_fail = {}

    rc, jout = _run_cmd(["journalctl", "-u", "openbot.service", "--since", "24 hours ago", "--no-pager", "-o", "cat"], timeout=10)
    diag = {"session_load_err": 0, "set_config_option": 0, "host_memory_low": 0, "acp_stopped": 0}
    if rc == 0 and jout:
        for ln in jout.splitlines():
            low = ln.lower()
            if "session/load" in low and "error" in low:
                diag["session_load_err"] += 1
            if "session/set_config_option" in low and "error" in low:
                diag["set_config_option"] += 1
            if "host_memory_low" in low:
                diag["host_memory_low"] += 1
            if "acp connection is not running" in low or "devin_exited" in low:
                diag["acp_stopped"] += 1
    return {"window_days": 7, "by_agent": by_agent, "delivery_issues_7d": deliv_fail, "journal_24h": diag}


def collect_automation() -> dict[str, Any]:
    prefixes = ("pi-gateway-", "pi-fleet-", "pi-personal-", "pi-ssd-", "pi-data-")
    _, raw = _run_cmd(["systemctl", "list-timers", "--all", "--no-legend", "--no-pager"], timeout=8)
    timers: list[dict[str, str]] = []
    for ln in raw.splitlines():
        parts = ln.split()
        unit = next((p for p in parts if p.endswith(".timer")), "")
        if not unit or not unit.startswith(prefixes):
            continue
        svc = unit[:-6] + ".service"
        _, res = _run_cmd(["systemctl", "show", svc, "-p", "Result", "-p", "ExecMainStatus", "--value"], timeout=4)
        vals = res.splitlines()
        timers.append({
            "timer": unit,
            "result": vals[0] if vals else "?",
            "exit": vals[1] if len(vals) > 1 else "?",
        })
    _, failed_raw = _run_cmd(["systemctl", "--failed", "--no-legend", "--plain"], timeout=5)
    failed_units = [ln.split()[0] for ln in failed_raw.splitlines() if ln.strip()]
    hb_path = Path("/var/lib/pi-gateway/watchdog-heartbeat.txt")
    hb_age = int(time.time() - hb_path.stat().st_mtime) if hb_path.is_file() else -1
    timing = _read_json(Path("/var/lib/pi-gateway/watchdog-timing.json"))
    return {"timers": timers, "failed_units": failed_units, "watchdog_hb_age_sec": hb_age, "watchdog_timing": timing}


def collect_resources() -> dict[str, Any]:
    mem: dict[str, int] = {}
    try:
        for ln in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            k, _, rest = ln.partition(":")
            if k in ("MemTotal", "MemAvailable", "SwapTotal", "SwapFree"):
                mem[k] = int(rest.strip().split()[0]) // 1024
    except (OSError, ValueError):
        pass
    cg_root = Path("/sys/fs/cgroup/system.slice/openbot.service")

    def _cg_mib(rel: str) -> int | None:
        p = cg_root / rel
        try:
            return int(p.read_text(encoding="utf-8").strip()) // 1048576
        except (OSError, ValueError):
            return None

    def _cg_kv(rel: str) -> dict[str, int]:
        out: dict[str, int] = {}
        p = cg_root / rel
        if p.is_file():
            for ln in p.read_text(encoding="utf-8", errors="replace").splitlines():
                parts = ln.split()
                if len(parts) == 2 and parts[1].isdigit():
                    out[parts[0]] = int(parts[1])
        return out

    _, ps_raw = _run_cmd(["ps", "-eo", "rss=,comm=", "--sort=-rss"], timeout=5)
    top_procs = []
    for ln in ps_raw.splitlines()[:8]:
        parts = ln.strip().split(None, 1)
        if len(parts) == 2 and parts[0].isdigit():
            top_procs.append({"comm": parts[1][:32], "rss_mib": int(parts[0]) // 1024})
    _, tmp_raw = _run_cmd(["df", "-P", "/tmp"], timeout=4)
    tmp_pct = "?"
    if len(tmp_raw.splitlines()) >= 2:
        cols = tmp_raw.splitlines()[1].split()
        if len(cols) >= 5:
            tmp_pct = cols[4]
    return {
        "host_mem_mib": mem,
        "tmp_used": tmp_pct,
        "openbot_cgroup": {
            "current_mib": _cg_mib("memory.current"),
            "peak_mib": _cg_mib("memory.peak"),
            "swap_mib": _cg_mib("memory.swap.current"),
            "agents_current_mib": _cg_mib("agents/memory.current"),
            "agents_peak_mib": _cg_mib("agents/memory.peak"),
            "events": _cg_kv("memory.events"),
            "swap_events": _cg_kv("memory.swap.events"),
        },
        "top_procs": top_procs,
    }


def collect_services(state_path: Path = DEFAULT_GATEWAY_STATE) -> dict[str, Any]:
    st = _read_json(state_path)
    _, d_raw = _run_cmd(["docker", "ps", "-a", "--format", "{{.Names}}|{{.Status}}"], timeout=8)
    containers = []
    for ln in sorted(d_raw.splitlines()):
        if "|" in ln:
            name, status = ln.split("|", 1)
            containers.append({"name": name, "status": status})
    _, ts_raw = _run_cmd(["tailscale", "status", "--json"], timeout=5)
    ts_state = "?"
    if ts_raw:
        try:
            ts_state = str(json.loads(ts_raw).get("BackendState", "?"))
        except ValueError:
            pass
    return {
        "containers": containers,
        "tailscale": ts_state,
        "internet_quality": st.get("internet_quality_status", "unknown"),
        "quake_sources_ok": st.get("quake_sources_ok", -1),
        "fault_count": st.get("fault_count", -1),
        "missing_evidence_count": st.get("missing_evidence_count", -1),
        "backup_pi_id": st.get("backup_pi_snapshot_id", ""),
        "backup_mac_id": st.get("backup_mac_snapshot_id", ""),
        "backup_drill_id": st.get("backup_drill_snapshot_id", ""),
    }


def collect_incidents(
    openbot_db: Path = DEFAULT_OPENBOT_DB,
    personal_ops_db: Path = DEFAULT_PERSONAL_OPS_DB,
    outbox_dir: Path = DEFAULT_OUTBOX_DIR,
    data_root: Path = DEFAULT_DATA_ROOT,
) -> dict[str, Any]:
    failed_runs: list[dict[str, Any]] = []
    con = _ro_connect(openbot_db)
    if con is not None:
        with closing(con):
            for r in con.execute(
                """SELECT COALESCE(r.name, rr.routine_name) AS name, rr.status, rr.created_at, rr.run_kind
                   FROM projection_routine_runs rr
                   LEFT JOIN projection_agent_routines r USING(routine_id)
                   WHERE rr.status IN ('failed', 'interrupted')
                     AND datetime(rr.created_at)>=datetime('now','-7 days')
                   ORDER BY rr.created_at DESC LIMIT 12"""
            ):
                failed_runs.append({
                    "name": r["name"], "status": r["status"], "kind": r["run_kind"], "at": _fmt_ts_local(r["created_at"])
                })
    po_dead = {"reminders": 0, "handoffs": 0}
    po_con = _ro_connect(personal_ops_db)
    if po_con is not None:
        with closing(po_con):
            po_dead["reminders"] = int(po_con.execute("SELECT count(*) FROM reminder_outbox WHERE state IN ('failed','dead_letter')").fetchone()[0])
            po_dead["handoffs"] = int(po_con.execute("SELECT count(*) FROM task_handoffs WHERE state IN ('failed','dead_letter')").fetchone()[0])
    outbox_stats = _read_json(outbox_dir / ".stats")
    sh_path = data_root / "OpenBot/Shared/system_health.md"
    recent_alerts: list[str] = []
    if sh_path.is_file():
        lines = [ln.strip() for ln in sh_path.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip().startswith("- **")]
        recent_alerts = lines[-8:]
    return {"failed_runs_7d": failed_runs, "po_dead_letters": po_dead, "outbox_stats": outbox_stats, "recent_health_alerts": recent_alerts}


def collect_deliveries(
    openbot_db: Path = DEFAULT_OPENBOT_DB,
    personal_ops_db: Path = DEFAULT_PERSONAL_OPS_DB,
    outbox_dir: Path = DEFAULT_OUTBOX_DIR,
) -> dict[str, Any]:
    outbox_files = [p for p in outbox_dir.glob("*.json") if not p.name.startswith(".")] if outbox_dir.is_dir() else []
    outbox = {"queued_files": len(outbox_files), "stats": _read_json(outbox_dir / ".stats")}
    po = {"reminders": {}, "handoffs": {}}
    po_con = _ro_connect(personal_ops_db)
    if po_con is not None:
        with closing(po_con):
            po["reminders"] = dict(po_con.execute("SELECT state, count(*) FROM reminder_outbox GROUP BY state").fetchall())
            po["handoffs"] = dict(po_con.execute("SELECT state, count(*) FROM task_handoffs GROUP BY state").fetchall())
    ob_24h: dict[str, int] = {}
    ob_7d: dict[str, int] = {}
    con = _ro_connect(openbot_db)
    if con is not None:
        with closing(con):
            ob_24h = dict(con.execute("SELECT status, count(*) FROM projection_deliveries WHERE datetime(created_at)>=datetime('now','-24 hours') GROUP BY status").fetchall())
            ob_7d = dict(con.execute("SELECT status, count(*) FROM projection_deliveries WHERE datetime(created_at)>=datetime('now','-7 days') GROUP BY status").fetchall())
    return {"outbox": outbox, "personal_ops": po, "openbot_24h": ob_24h, "openbot_7d": ob_7d}


def collect_security(openbot_db: Path = DEFAULT_OPENBOT_DB) -> dict[str, Any]:
    _, nnp = _run_cmd(["systemctl", "show", "openbot.service", "-p", "NoNewPrivileges", "--value"], timeout=4)
    _, cs = _run_cmd(["docker", "inspect", "-f", "{{.State.Status}}", "crowdsec"], timeout=5)
    _, ufw = _run_cmd(["systemctl", "is-active", "ufw"], timeout=4)
    _, vw = _run_cmd(["docker", "inspect", "-f", "{{.State.Status}}", "vaultwarden"], timeout=5)
    access_profiles: dict[str, int] = {}
    con = _ro_connect(openbot_db)
    if con is not None:
        with closing(con):
            access_profiles = dict(
                con.execute("SELECT COALESCE(json_extract(agent_json,'$.access'),'?'), count(*) FROM projection_agents GROUP BY 1").fetchall()
            )
    return {
        "openbot_no_new_privileges": nnp or "?",
        "ufw_service": ufw or "?",
        "crowdsec_container": cs or "absent",
        "vaultwarden_container": vw or "absent",
        "agent_access_profiles": access_profiles,
    }


def collect_spider(spider_db: Path = DEFAULT_SPIDER_DB, personal_ops_db: Path = DEFAULT_PERSONAL_OPS_DB) -> dict[str, Any]:
    con = _ro_connect(spider_db)
    if con is None:
        return {"available": False}
    with closing(con):
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        total = int(con.execute("SELECT count(*) FROM basvuru").fetchone()[0])
        by_status = dict(con.execute("SELECT COALESCE(durum,'belirsiz'), count(*) FROM basvuru GROUP BY 1").fetchall())
        addr_co, addr_apps = _spider_actionable_addresses(con)
        q_pend = int(con.execute("SELECT count(*) FROM tarama_kuyrugu WHERE durum='bekliyor'").fetchone()[0]) if "tarama_kuyrugu" in tables else 0
        platforms = []
        if "platform_senkron" in tables:
            for r in con.execute("SELECT platform, durum, son_basarili_ts, kontrol_edilen, yeni_olay, hata_metin FROM platform_senkron ORDER BY platform"):
                ts = datetime.fromtimestamp(float(r["son_basarili_ts"]), tz=TZ).strftime("%m-%d %H:%M") if r["son_basarili_ts"] else "-"
                platforms.append({
                    "platform": r["platform"], "status": r["durum"], "last_ok": ts,
                    "checked": int(r["kontrol_edilen"] or 0), "new_events": int(r["yeni_olay"] or 0),
                    "has_error": bool((r["hata_metin"] or "").strip()),
                })
        ok_check = con.execute("PRAGMA quick_check(1)").fetchone()[0] == "ok"
    runs = []
    po = _ro_connect(personal_ops_db)
    if po is not None:
        with closing(po):
            if po.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='execution_runs'").fetchone():
                runs = [dict(r) for r in po.execute("SELECT workflow, status, items_verified, items_pending, updated_at FROM execution_runs WHERE agent='spider' ORDER BY updated_at DESC LIMIT 5")]
    return {
        "available": True, "integrity_ok": ok_check, "total_applications": total,
        "by_status": by_status, "actionable_address_companies": addr_co,
        "actionable_address_apps": addr_apps, "pending_detail_queue": q_pend,
        "platforms": platforms, "recent_runs": runs,
    }


def collect_dijitaluni(
    openbot_db: Path = DEFAULT_OPENBOT_DB,
    personal_ops_db: Path = DEFAULT_PERSONAL_OPS_DB,
    data_root: Path = DEFAULT_DATA_ROOT,
) -> dict[str, Any]:
    now_dt = datetime.now(timezone.utc)
    obs = {"status": "uninitialized", "age_h": None, "detail": ""}
    cal_cnt, task_cnt = 0, 0
    runs: list[dict[str, Any]] = []
    po = _ro_connect(personal_ops_db)
    if po is not None:
        with closing(po):
            at = po.execute("SELECT value FROM sync_state WHERE key='obs_dijitaluni_at'").fetchone()
            st = po.execute("SELECT value FROM sync_state WHERE key='obs_dijitaluni_status'").fetchone()
            dt = po.execute("SELECT value FROM sync_state WHERE key='obs_dijitaluni_detail'").fetchone()
            obs = {
                "status": st[0] if st else "uninitialized",
                "age_h": _parse_iso_age_h(at[0] if at else None, now_dt),
                "detail": dt[0] if dt else "",
            }
            cal_cnt = int(po.execute("SELECT count(*) FROM calendar_events WHERE source='dijitaluni' AND status!='cancelled'").fetchone()[0])
            task_cnt = int(po.execute("SELECT count(*) FROM tasks WHERE owner_agent='dijitaluni' AND status NOT IN ('done','cancelled')").fetchone()[0])
            if po.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='execution_runs'").fetchone():
                runs = [dict(r) for r in po.execute("SELECT workflow, status, items_verified, items_pending, updated_at FROM execution_runs WHERE agent='dijitaluni' ORDER BY updated_at DESC LIMIT 5")]
    routines_summary = []
    ws_path = None
    tracker_linked = False
    con = _ro_connect(openbot_db)
    if con is not None:
        with closing(con):
            row_a = con.execute(
                "SELECT agent_id, agent_json FROM projection_agents WHERE json_extract(agent_json,'$.name')='DijitalÜni'"
            ).fetchone()
            if row_a:
                aid = row_a["agent_id"]
                ws_path = Path(json.loads(row_a["agent_json"]).get("workspacePath") or "")
                all_r = con.execute("SELECT routine_id, name, active, instruction FROM projection_agent_routines WHERE agent_id=?", (aid,)).fetchall()
                tracker_ids = [r["routine_id"] for r in all_r if r["active"] == 0 and "canlı ders" in (r["name"] or "").lower()]
                for r in all_r:
                    if r["active"] == 1 and any(tid in (r["instruction"] or "") for tid in tracker_ids):
                        tracker_linked = True
                    ok_7d = con.execute(
                        "SELECT count(*) FROM projection_routine_runs WHERE routine_id=? AND status='succeeded' AND datetime(created_at)>=datetime('now','-7 days')",
                        (r["routine_id"],),
                    ).fetchone()[0]
                    routines_summary.append({"name": r["name"], "active": bool(r["active"]), "ok_7d": int(ok_7d)})
    helpers = {}
    if ws_path and ws_path.is_dir():
        for h in ("quiz_relay.py", "maintenance.py"):
            helpers[h] = any(ws_path.rglob(h))
    return {
        "observation": obs,
        "personal_ops_calendar_events": cal_cnt,
        "personal_ops_open_tasks": task_cnt,
        "starter_tracker_linked": tracker_linked,
        "helpers_present": helpers,
        "routines": routines_summary,
        "recent_runs": runs,
    }


def collect_audit(
    openbot_db: Path = DEFAULT_OPENBOT_DB,
    personal_ops_db: Path = DEFAULT_PERSONAL_OPS_DB,
    spider_db: Path = DEFAULT_SPIDER_DB,
    data_root: Path = DEFAULT_DATA_ROOT,
    remote_dir: Path = DEFAULT_REMOTE_DIR,
) -> dict[str, Any]:
    findings: list[str] = []
    parity: list[dict[str, Any]] = []
    template_diffs: list[str] = []
    con = _ro_connect(openbot_db)
    if con is not None:
        with closing(con):
            parity = _instruction_parity(con)
            if parity:
                findings.append(f"Olay↔projeksiyon talimat uyuşmazlığı: {len(parity)} rutin ({', '.join(d['name'] for d in parity)})")
            tpl_dir = remote_dir / "config/openbot/fleet"
            if tpl_dir.is_dir():
                for (blob,) in con.execute("SELECT agent_json FROM projection_agents"):
                    aj = json.loads(blob)
                    name = aj.get("name") or ""
                    if name not in USER_AGENTS:
                        continue
                    slug = name.lower().replace("i̇", "i").replace("ü", "u")
                    tpl = tpl_dir / f"{slug}.md"
                    live = Path(aj.get("workspacePath") or "/none") / "AGENTS.md"
                    if tpl.is_file() and live.is_file():
                        ref = tpl.read_text(encoding="utf-8", errors="replace")
                        cur = live.read_text(encoding="utf-8", errors="replace")
                        pat = re.escape(ref).replace("__OWNER_NAME__", "[^\\n]*")
                        if not re.fullmatch(pat, cur):
                            template_diffs.append(name)
    shared_broken = []
    for fname in SHARED_OWNERS:
        left = data_root / "fleet/shared" / fname
        right = data_root / "OpenBot/Shared" / fname
        if left.exists() and right.exists():
            try:
                if not left.samefile(right):
                    shared_broken.append(fname)
            except OSError:
                shared_broken.append(fname)
    if shared_broken:
        findings.append(f"Paylaşılan dosya bağlantısı kopuk: {', '.join(shared_broken)}")

    db_ok = {}
    dbs: list[tuple[str, Path]] = [("personal-ops.db", personal_ops_db), ("spider.db", spider_db)]
    intel_db = personal_ops_db.with_name("personal-intel.db")
    if intel_db.exists():
        dbs.append(("personal-intel.db", intel_db))
    for label, p in dbs:
        c = _ro_connect(p)
        if c is not None:
            with closing(c):
                db_ok[label] = c.execute("PRAGMA quick_check(1)").fetchone()[0] == "ok"
                if label == "personal-intel.db" and db_ok[label]:
                    try:
                        row = c.execute("SELECT enabled, last_tick FROM observer_state WHERE id=1").fetchone()
                        if row and row["enabled"] and row["last_tick"]:
                            age_h = _parse_iso_age_h(row["last_tick"], datetime.now(timezone.utc))
                            if age_h is not None and age_h > 0.25:
                                findings.append("Kişisel gözlemci (personal-intel.db) son 15 dakikada güncellenmedi")
                    except sqlite3.Error:
                        findings.append("personal-intel.db şema kontrolü başarısız")
        else:
            db_ok[label] = False
        if not db_ok[label]:
            findings.append(f"Veritabanı kontrol hatası/eksik: {label}")

    return {
        "ok": len(findings) == 0,
        "findings": findings,
        "instruction_drift": parity,
        "workspace_template_diffs": template_diffs,
        "shared_broken": shared_broken,
        "db_integrity": db_ok,
    }


def collect_overview(
    openbot_db: Path = DEFAULT_OPENBOT_DB,
    personal_ops_db: Path = DEFAULT_PERSONAL_OPS_DB,
    spider_db: Path = DEFAULT_SPIDER_DB,
    state_path: Path = DEFAULT_GATEWAY_STATE,
    outbox_dir: Path = DEFAULT_OUTBOX_DIR,
    data_root: Path = DEFAULT_DATA_ROOT,
) -> dict[str, Any]:
    st = _read_json(state_path)
    fleet = collect_fleet(openbot_db, personal_ops_db, spider_db, data_root)
    routines = collect_routines(openbot_db)
    auto = collect_automation()
    res = collect_resources()
    deliv = collect_deliveries(openbot_db, personal_ops_db, outbox_dir)
    return {
        "ts": st.get("ts", "?"),
        "internet_quality": st.get("internet_quality_status", "unknown"),
        "dns_ms": st.get("dns_latency_ms", -1),
        "dns_sli_24h": st.get("dns_sli_24h_pct", -1),
        "fault_count": st.get("fault_count", -1),
        "missing_evidence_count": st.get("missing_evidence_count", -1),
        "host_mem_mib": res["host_mem_mib"],
        "openbot_mem_mib": res["openbot_cgroup"]["current_mib"],
        "failed_units": auto["failed_units"],
        "watchdog_hb_age_sec": auto["watchdog_hb_age_sec"],
        "active_routines": routines.get("active_count", 0),
        "instruction_drift_count": len(routines.get("instruction_drift", [])),
        "outbox_queued": deliv["outbox"]["queued_files"],
        "agents": {k: {"status": v["status"], "last_ok": _fmt_ts_local(v["last_ok_at"]), "pending": v["pending"]} for k, v in fleet["agents"].items()},
    }


def _format_text(cmd: str, data: dict[str, Any]) -> str:
    if cmd == "overview":
        mem = data["host_mem_mib"]
        lines = [
            "=== Sistem & Filo Operasyon Özeti ===",
            f"İnternet: {data['internet_quality']} · DNS: {data['dns_ms']} ms (24s SLI %{data['dns_sli_24h']})",
            f"Arıza: {data['fault_count']} · Eksik kanıt: {data['missing_evidence_count']} · Başarısız unit: {len(data['failed_units'])}",
            f"Bellek: host boş {mem.get('MemAvailable', '?')}/{mem.get('MemTotal', '?')} MiB · OpenBot {data['openbot_mem_mib']} MiB",
            f"Watchdog nabız: {data['watchdog_hb_age_sec']} sn · Outbox kuyruk: {data['outbox_queued']} · Aktif rutin: {data['active_routines']} (talimat sapması: {data['instruction_drift_count']})",
            "Ajanlar:",
        ]
        for name, info in data["agents"].items():
            tail = f" · {info['pending']}" if info["pending"] else ""
            lines.append(f"  - {name}: {info['status']} (son başarı {info['last_ok']}{tail})")
        return "\n".join(lines)
    if cmd == "fleet":
        lines = ["=== Ajan Sağlık Merkezi ==="]
        for name, info in data["agents"].items():
            tail = f" · {info['pending']}" if info["pending"] else ""
            lines.append(
                f"  {name:11s} | {info['status']:12s} | rutin={info['active_routines']} | 7g ok={info['runs_7d_ok']} hata={info['runs_7d_fail']} kesinti={info['runs_7d_interrupted']} | son={_fmt_ts_local(info['last_ok_at'])}{tail}"
            )
        lines.append("Paylaşılan panolar:")
        for fname, sh in data["shared"].items():
            lines.append(f"  - {fname} ({sh['owner']}): {sh['bytes']} B · yaş {sh['age_h']}s")
        if data["recent_runs"]:
            lines.append("Son işlem kanıtları:")
            for r in data["recent_runs"]:
                lines.append(f"  - {r['agent']}/{r['workflow']}: {r['status']} (doğrulanan={r['items_verified']}, bekleyen={r['items_pending']})")
        return "\n".join(lines)
    if cmd == "routines":
        if "error" in data:
            return data["error"]
        lines = [
            f"=== OpenBot Rutinleri (aktif={data['active_count']}, mükerrer={data['duplicates']}, gecikmiş={data['overdue']}, olay↔projeksiyon sapması={len(data['instruction_drift'])}) ==="
        ]
        if data["instruction_drift"]:
            lines.append("Talimat sapması (OpenBot arayüzünden yeniden kaydedilmeli):")
            for d in data["instruction_drift"]:
                lines.append(f"  - {d['agent']} / {d['name']} (olay={d['event_len']} kr, projeksiyon={d['projection_len']} kr)")
        for r in data["routines"]:
            st = "aktif" if r["active"] else "pasif"
            chk = " check_script" if r["has_check"] else ""
            lines.append(
                f"  - [{st}] {r['agent']} · {r['name']} ({r['schedule']}): son={r['last_status']}, sonraki={r['next_run']}, max_gecikme={r['max_lag_sec']}s{chk}"
            )
        return "\n".join(lines)
    if cmd == "providers":
        d = data["journal_24h"]
        lines = [
            "=== Sağlayıcı & Kullanım Özeti (7g) ===",
            f"24s günlük: set_config_option={d['set_config_option']} · host_memory_low={d['host_memory_low']} · session_load_err={d['session_load_err']} · acp_stopped={d['acp_stopped']}",
        ]
        for name, b in sorted(data["by_agent"].items(), key=lambda kv: -kv[1]["records"]):
            fails = data["delivery_issues_7d"].get(name, 0)
            lines.append(
                f"  - {name:11s}: kayıt={b['records']} · giriş={b['input_tokens']} çıkış={b['output_tokens']} önbellek={b['cache_tokens']} · teslim_sorun={fails}"
            )
        return "\n".join(lines)
    if cmd == "automation":
        t = data["watchdog_timing"]
        lines = [
            f"=== Otomasyon & Zamanlayıcılar (başarısız unit={len(data['failed_units'])}, watchdog nabız={data['watchdog_hb_age_sec']}s) ==="
        ]
        if t:
            lines.append(f"Son watchdog süresi: {t.get('duration_ms', '?')} ms (uyarı={t.get('alerts_triggered', 0)})")
        if data["failed_units"]:
            lines.append("Başarısız birimler: " + ", ".join(data["failed_units"]))
        for item in data["timers"]:
            lines.append(f"  - {item['timer']}: result={item['result']} exit={item['exit']}")
        return "\n".join(lines)
    if cmd == "resources":
        m = data["host_mem_mib"]
        cg = data["openbot_cgroup"]
        ev = cg["events"]
        sev = cg["swap_events"]
        lines = [
            "=== Kaynak & Bellek Durumu ===",
            f"Host RAM: boş {m.get('MemAvailable', '?')}/{m.get('MemTotal', '?')} MiB · Swap boş {m.get('SwapFree', '?')}/{m.get('SwapTotal', '?')} MiB · /tmp {data['tmp_used']}",
            f"OpenBot cgroup: anlık={cg['current_mib']} MiB, zirve={cg['peak_mib']} MiB, swap={cg['swap_mib']} MiB · agents={cg['agents_current_mib']}/{cg['agents_peak_mib']} MiB",
            f"Bellek olayları: high={ev.get('high', 0)} max={ev.get('max', 0)} oom_kill={ev.get('oom_kill', 0)} · swap_fail={sev.get('fail', 0)}",
            "En yüksek RSS süreçler:",
        ]
        for p in data["top_procs"]:
            lines.append(f"  - {p['comm']}: {p['rss_mib']} MiB")
        return "\n".join(lines)
    if cmd == "services":
        lines = [
            "=== Servisler & Konteynerler ===",
            f"İnternet: {data['internet_quality']} · Tailscale: {data['tailscale']} · Deprem kaynakları: {data['quake_sources_ok']}/2 · Arıza: {data['fault_count']}",
            f"Yedek Pasaportu: Pi={data['backup_pi_id'] or '-'} · Mac={data['backup_mac_id'] or '-'} · Tatbikat={data['backup_drill_id'] or '-'}",
        ]
        for c in data["containers"]:
            lines.append(f"  - {c['name']}: {c['status']}")
        return "\n".join(lines)
    if cmd == "incidents":
        lines = [
            "=== Son Olaylar & Arıza Özeti ===",
            f"Personal Ops ölü mektup: hatırlatma={data['po_dead_letters']['reminders']}, aktarım={data['po_dead_letters']['handoffs']}",
            f"Outbox sayaçları: teslim={data['outbox_stats'].get('delivered', 0)}, tekrar={data['outbox_stats'].get('retried', 0)}, süre_sonu={data['outbox_stats'].get('expired', 0)}, hata={data['outbox_stats'].get('failed', 0)}",
        ]
        if data["failed_runs_7d"]:
            lines.append("Son 7g başarısız/kesilen rutinler:")
            for r in data["failed_runs_7d"]:
                lines.append(f"  - {r['at']} {r['name']} ({r['kind']}): {r['status']}")
        if data["recent_health_alerts"]:
            lines.append("Son system_health.md kayıtları:")
            for a in data["recent_health_alerts"]:
                lines.append(f"  {a}")
        return "\n".join(lines)
    if cmd == "deliveries":
        lines = [
            "=== Bildirim & Aktarım Kuyrukları ===",
            f"Outbox bekleyen dosya: {data['outbox']['queued_files']} · istatistik: {json.dumps(data['outbox']['stats'], ensure_ascii=False)}",
            f"Personal Ops hatırlatma: {data['personal_ops']['reminders']} · aktarım: {data['personal_ops']['handoffs']}",
            f"OpenBot teslimat (24s): {data['openbot_24h']} · (7g): {data['openbot_7d']}",
        ]
        return "\n".join(lines)
    if cmd == "security":
        return "\n".join([
            "=== Güvenlik Operasyon Durumu ===",
            f"OpenBot sandbox NoNewPrivileges: {data['openbot_no_new_privileges']}",
            f"UFW: {data['ufw_service']} · CrowdSec: {data['crowdsec_container']} · Vaultwarden: {data['vaultwarden_container']}",
            f"Ajan erişim profilleri: {data['agent_access_profiles']} (etki alanı ayrımı + ops-broker etkin)",
        ])
    if cmd == "spider":
        if not data.get("available"):
            return "Spider veritabanı bulunamadı."
        lines = [
            "=== Spider Operasyon Durumu ===",
            f"Bütünlük: {'OK' if data['integrity_ok'] else 'HATA'} · Toplam başvuru: {data['total_applications']} · Detay kuyruğu: {data['pending_detail_queue']}",
            f"Gerçek adres adayı: {data['actionable_address_companies']} firma ({data['actionable_address_apps']} başvuru)",
            f"Durum dağılımı: {data['by_status']}",
            "Platform senkronu:",
        ]
        for p in data["platforms"]:
            err = " [HATA]" if p["has_error"] else ""
            lines.append(f"  - {p['platform']}: {p['status']} · son={p['last_ok']} · kontrol={p['checked']} · yeni={p['new_events']}{err}")
        return "\n".join(lines)
    if cmd == "dijitaluni":
        obs = data["observation"]
        lines = [
            "=== DijitalÜni Operasyon Durumu ===",
            f"Son gözlem: durum={obs['status']} · yaş={obs['age_h']}s · detay={obs['detail'] or '-'}",
            f"Personal Ops: takvim={data['personal_ops_calendar_events']} · açık görev={data['personal_ops_open_tasks']}",
            f"Salı başlatıcı → 5 dk takip bağlantısı: {'doğrulandı' if data['starter_tracker_linked'] else 'KOPUK'} · yardımcılar={data['helpers_present']}",
        ]
        for r in data["routines"]:
            lines.append(f"  - [{'aktif' if r['active'] else 'pasif'}] {r['name']}: 7g başarılı={r['ok_7d']}")
        return "\n".join(lines)
    if cmd == "audit":
        status_label = "TEMİZ" if data["ok"] else f"{len(data['findings'])} BULGU"
        lines = [
            f"=== Mimari & Tutarlılık Denetimi ({status_label}) ===",
            f"SQLite bütünlüğü: {data['db_integrity']}",
            f"Canlı özelleştirilmiş çalışma alanları (şablondan farklı, üzerine yazılmaz): {', '.join(data['workspace_template_diffs']) or 'yok'}",
        ]
        for f in data["findings"]:
            lines.append(f"  - BULGU: {f}")
        return "\n".join(lines)
    return json.dumps(data, ensure_ascii=False, indent=2)


def self_check() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        sp = root / "spider.db"
        with closing(sqlite3.connect(sp)) as con, con:
            con.executescript("""
                CREATE TABLE ilan (ilan_id TEXT, platform TEXT, sirket TEXT, konum_acik TEXT);
                CREATE TABLE basvuru (ilan_id TEXT, platform TEXT, durum TEXT);
                CREATE TABLE firma (ad TEXT, adres TEXT, adres_guven TEXT);
                CREATE TABLE adres_deneme (ad TEXT, durum TEXT, son_deneme REAL);
                CREATE TABLE tarama_kuyrugu (durum TEXT);
                INSERT INTO ilan VALUES ('1','kariyer','ActiveCo',''), ('2','kariyer','ClosedCo',''), ('3','kariyer','DoneCo','');
                INSERT INTO basvuru VALUES ('1','kariyer','basvuruldu'), ('2','kariyer','basvuruldu'), ('3','kariyer','basvuruldu');
                INSERT INTO firma VALUES ('DoneCo','Cadde 1','dogrulanmis');
                INSERT INTO adres_deneme VALUES ('ClosedCo','kapatildi',1000);
            """)
        res = collect_spider(sp, root / "missing-po.db")
        assert res["available"] is True and res["actionable_address_companies"] == 1
        assert res["actionable_address_apps"] == 1
    print("[fleet-ops] self-check OK")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Read-only Jarvis full-system & OpenBot fleet reports")
    ap.add_argument(
        "report",
        choices=(
            "overview", "fleet", "routines", "providers", "automation",
            "resources", "services", "incidents", "deliveries", "security",
            "spider", "dijitaluni", "audit", "self-check",
        ),
    )
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if args.report == "self-check":
        return self_check()
    collectors = {
        "overview": collect_overview,
        "fleet": collect_fleet,
        "routines": collect_routines,
        "providers": collect_providers,
        "automation": collect_automation,
        "resources": collect_resources,
        "services": collect_services,
        "incidents": collect_incidents,
        "deliveries": collect_deliveries,
        "security": collect_security,
        "spider": collect_spider,
        "dijitaluni": collect_dijitaluni,
        "audit": collect_audit,
    }
    data = collectors[args.report]()
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        print(_format_text(args.report, data))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
