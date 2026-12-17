#!/usr/bin/env python3
"""Zero-LLM OpenBot routine check_script helpers.

OpenBot runs an executable from an agent's workspace `scripts/` directory
before each scheduled turn. Printing `{"wakeAgent": false}` as the final
non-empty stdout line skips the scheduled turn without waking any LLM.
"""
from __future__ import annotations

import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import tempfile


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
            if last_human:
                unanswered = con.execute(
                    """SELECT count(*) AS n FROM projection_thread_messages
                       WHERE thread_id = ? AND author = 'assistant'
                         AND item_type = 'final_answer' AND created_at > ?""",
                    (tid, last_human),
                ).fetchone()["n"]
            else:
                unanswered = con.execute(
                    """SELECT count(*) AS n FROM projection_thread_messages
                       WHERE thread_id = ? AND author = 'assistant'
                         AND item_type = 'final_answer'""",
                    (tid,),
                ).fetchone()["n"]
    except sqlite3.Error as exc:
        return {"wakeAgent": True, "reason": f"db_error:{type(exc).__name__}"}
    wake = unanswered < max(1, max_unanswered)
    return {"wakeAgent": wake, "unanswered": unanswered, "limit": max(1, max_unanswered)}


def check_spider_addresses(spider_db: Path) -> dict:
    """Wake Spider's address-enrichment routine only when applied companies lack verified addresses."""
    if not spider_db.exists():
        return {"wakeAgent": False, "reason": "db_missing", "pending": 0}
    try:
        with closing(_connect_ro(spider_db)) as con:
            n = con.execute(
                """SELECT COUNT(DISTINCT i.sirket) AS c
                   FROM basvuru b
                   JOIN ilan i ON i.ilan_id = b.ilan_id AND i.platform = b.platform
                   WHERE i.sirket IS NOT NULL AND i.sirket != ''
                     AND (i.konum_acik IS NULL OR i.konum_acik = '')
                     AND i.sirket NOT IN (SELECT ad FROM firma WHERE adres_guven = 'yetersiz')"""
            ).fetchone()["c"]
    except sqlite3.Error as exc:
        return {"wakeAgent": False, "reason": f"db_error:{type(exc).__name__}", "pending": 0}
    return {"wakeAgent": n > 0, "pending": n}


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
    ap.add_argument("check", choices=("cipher-engagement", "spider-addresses", "self-check"))
    ap.add_argument("--openbot-db", type=Path,
                    default=Path(os.environ.get("OPENBOT_STATE_DIR", "/mnt/ssd/openbot-native/config/OpenBot")) / "openbot.db")
    ap.add_argument("--spider-db", type=Path,
                    default=Path(os.environ.get("OPENBOT_DATA_ROOT", "/mnt/ssd/openbot-native")) / "fleet/spider/basvurular/spider.db")
    ap.add_argument("--max-unanswered", type=int, default=2)
    args = ap.parse_args(argv)

    if args.check == "self-check":
        return self_check()
    if args.check == "cipher-engagement":
        out = check_cipher_engagement(args.openbot_db, args.max_unanswered)
    else:
        out = check_spider_addresses(args.spider_db)
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
