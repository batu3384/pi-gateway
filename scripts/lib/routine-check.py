#!/usr/bin/env python3
"""Zero-LLM OpenBot routine check_script helpers.

OpenBot runs an executable from an agent's workspace `scripts/` directory
before each scheduled turn. Printing `{"wakeAgent": false}` as the final
non-empty stdout line skips the scheduled turn without waking any LLM.
"""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Istanbul")


def _connect_ro(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=2.0)
    con.row_factory = sqlite3.Row
    return con


def check_cipher_engagement(openbot_db: Path, max_unanswered: int = 2) -> dict:
    """Skip Cipher's scheduled English turn if user skipped the last N turns."""
    if not openbot_db.exists():
        return {"wakeAgent": True, "reason": "db_missing"}
    try:
        with closing(_connect_ro(openbot_db)) as con:
            row = con.execute(
                "SELECT json_extract(agent_json, '$.threadId') AS tid "
                "FROM projection_agents WHERE json_extract(agent_json, '$.name') = 'Cipher'"
            ).fetchone()
            if not row or not row["tid"]:
                return {"wakeAgent": True, "reason": "agent_not_found"}
            tid = row["tid"]
            last_human = con.execute(
                """SELECT max(created_at) AS ts FROM projection_thread_messages
                   WHERE thread_id = ? AND author = 'user' AND item_type IS NULL""",
                (tid,),
            ).fetchone()["ts"]
            cols = {r[1] for r in con.execute("PRAGMA table_info(projection_thread_messages)")}
            tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            routine_filter = ""
            if "turn_id" in cols and {"projection_routine_runs", "projection_deliveries"} <= tables:
                has_runs = con.execute(
                    "SELECT 1 FROM projection_routine_runs WHERE run_kind='scheduled' LIMIT 1"
                ).fetchone()
                if has_runs:
                    routine_filter = (
                        " AND turn_id IN (SELECT d.turn_id FROM projection_routine_runs rr"
                        " JOIN projection_deliveries d USING(delivery_id)"
                        " WHERE rr.run_kind='scheduled' AND d.turn_id IS NOT NULL)"
                    )
            if last_human:
                unanswered = con.execute(
                    f"""SELECT count(*) AS n FROM projection_thread_messages
                       WHERE thread_id = ? AND author = 'assistant'
                         AND item_type = 'final_answer' AND created_at > ?{routine_filter}""",
                    (tid, last_human),
                ).fetchone()["n"]
            else:
                unanswered = con.execute(
                    f"""SELECT count(*) AS n FROM projection_thread_messages
                       WHERE thread_id = ? AND author = 'assistant'
                         AND item_type = 'final_answer'{routine_filter}""",
                    (tid,),
                ).fetchone()["n"]
    except sqlite3.Error as exc:
        return {"wakeAgent": True, "reason": f"db_error:{type(exc).__name__}"}
    wake = unanswered < max(1, max_unanswered)
    return {"wakeAgent": wake, "unanswered": unanswered, "limit": max(1, max_unanswered)}


def check_spider_addresses(spider_db: Path, retry_days: int = 7, now_ts: float | None = None) -> dict:
    """Wake Spider's address-enrichment routine only when actionable applied companies lack addresses."""
    if not spider_db.exists():
        return {"wakeAgent": False, "reason": "db_missing", "pending": 0, "pending_applications": 0}
    try:
        with closing(_connect_ro(spider_db)) as con:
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
                f"""SELECT COUNT(DISTINCT i.sirket) AS c, COUNT(*) AS apps
                   FROM ilan i
                   JOIN (SELECT DISTINCT ilan_id, platform FROM basvuru) b
                     ON b.ilan_id = i.ilan_id AND b.platform = i.platform
                   WHERE i.sirket IS NOT NULL AND trim(i.sirket) != ''
                     AND (i.konum_acik IS NULL OR trim(i.konum_acik) = '')
                     {extra}""",
                params,
            ).fetchone()
            n, apps = int(row["c"]), int(row["apps"])
    except sqlite3.Error as exc:
        return {"wakeAgent": False, "reason": f"db_error:{type(exc).__name__}", "pending": 0, "pending_applications": 0}
    return {"wakeAgent": n > 0, "pending": n, "pending_applications": apps}


def _host_mem_available_mib() -> int | None:
    try:
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        return None
    return None


def check_priority_window(
    now: datetime | None = None,
    min_avail_mib: int = 350,
    mem_avail_mib: int | None = None,
) -> dict:
    """Defer low-priority (P3) background routines during P0 live-class window or severe RAM pressure."""
    local = (now or datetime.now(timezone.utc)).astimezone(TZ)
    mins = local.hour * 60 + local.minute
    # Tuesday 13:35..17:15 Europe/Istanbul is protected for DijitalÜni live Statistics class (P0).
    if local.weekday() == 1 and (13 * 60 + 35) <= mins <= (17 * 60 + 15):
        return {"wakeAgent": False, "reason": "p0_live_class_window", "local_time": local.strftime("%H:%M")}
    avail = _host_mem_available_mib() if mem_avail_mib is None else mem_avail_mib
    if avail is not None and avail < max(64, min_avail_mib):
        return {"wakeAgent": False, "reason": "host_memory_low", "mem_avail_mib": avail, "min_mib": min_avail_mib}
    return {"wakeAgent": True, "reason": "ok", "mem_avail_mib": avail}


def self_check() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        ob = root / "openbot.db"
        with closing(sqlite3.connect(ob)) as con, con:
            con.executescript(
                """
                CREATE TABLE projection_agents (agent_json TEXT);
                CREATE TABLE projection_thread_messages (
                    thread_id TEXT, author TEXT, item_type TEXT, created_at TEXT
                );
                INSERT INTO projection_agents VALUES ('{"name":"Cipher","threadId":"t-cipher"}');
                INSERT INTO projection_thread_messages VALUES
                    ('t-cipher','user',NULL,'2026-12-15T10:00:00Z'),
                    ('t-cipher','assistant','final_answer','2026-12-16T10:00:00Z'),
                    ('t-cipher','assistant','final_answer','2026-12-17T10:00:00Z');
                """
            )
        assert check_cipher_engagement(ob, 2)["wakeAgent"] is False
        with closing(sqlite3.connect(ob)) as con, con:
            con.execute(
                "INSERT INTO projection_thread_messages VALUES ('t-cipher','user',NULL,'2026-12-17T12:00:00Z')"
            )
        assert check_cipher_engagement(ob, 2)["wakeAgent"] is True

        sp = root / "spider.db"
        with closing(sqlite3.connect(sp)) as con, con:
            con.executescript(
                """
                CREATE TABLE ilan (ilan_id TEXT, platform TEXT, sirket TEXT, konum_acik TEXT);
                CREATE TABLE basvuru (ilan_id TEXT, platform TEXT);
                CREATE TABLE firma (ad TEXT, adres_guven TEXT);
                INSERT INTO ilan VALUES ('1','kariyer','Acme','');
                INSERT INTO ilan VALUES ('2','kariyer','Unapplied','');
                INSERT INTO basvuru VALUES ('1','kariyer');
                """
            )
        res = check_spider_addresses(sp)
        assert res["wakeAgent"] is True and res["pending"] == 1
        with closing(sqlite3.connect(sp)) as con, con:
            con.execute("UPDATE ilan SET konum_acik='Cadde 1' WHERE ilan_id='1'")
        res2 = check_spider_addresses(sp)
        assert res2["wakeAgent"] is False and res2["pending"] == 0
    print("[routine-check] self-check OK")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Zero-LLM OpenBot routine check_script helpers")
    ap.add_argument("check", choices=("cipher-engagement", "spider-addresses", "priority-window", "self-check"))
    ap.add_argument("--openbot-db", type=Path,
                    default=Path(os.environ.get("OPENBOT_STATE_DIR", "/mnt/ssd/openbot-native/config/OpenBot")) / "openbot.db")
    ap.add_argument("--spider-db", type=Path,
                    default=Path(os.environ.get("OPENBOT_DATA_ROOT", "/mnt/ssd/openbot-native")) / "fleet/spider/basvurular/spider.db")
    ap.add_argument("--max-unanswered", type=int, default=2)
    ap.add_argument("--retry-days", type=int, default=7)
    ap.add_argument("--min-avail-mib", type=int, default=350)
    args = ap.parse_args(argv)

    if args.check == "self-check":
        return self_check()
    if args.check == "cipher-engagement":
        out = check_cipher_engagement(args.openbot_db, args.max_unanswered)
    elif args.check == "priority-window":
        out = check_priority_window(min_avail_mib=args.min_avail_mib)
    else:
        out = check_spider_addresses(args.spider_db, retry_days=args.retry_days)
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
