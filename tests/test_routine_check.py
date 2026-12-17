from contextlib import closing
import importlib.util
from pathlib import Path
import sqlite3
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/lib/routine-check.py"


def load_mod():
    spec = importlib.util.spec_from_file_location("routine_check", SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class RoutineCheckTests(unittest.TestCase):
    def test_self_check(self):
        mod = load_mod()
        self.assertEqual(mod.self_check(), 0)

    def test_cipher_skips_after_two_unanswered_and_wakes_on_reply(self):
        mod = load_mod()
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "openbot.db"
            with closing(sqlite3.connect(db)) as con, con:
                con.executescript("""
                    CREATE TABLE projection_agents (agent_json TEXT);
                    CREATE TABLE projection_thread_messages (
                        thread_id TEXT, author TEXT, item_type TEXT, created_at TEXT
                    );
                    INSERT INTO projection_agents VALUES ('{"name":"Cipher","threadId":"th-c"}');
                    INSERT INTO projection_thread_messages VALUES
                        ('th-c','user',NULL,'2026-12-14T15:00:00Z'),
                        ('th-c','user','routine','2026-12-15T15:30:00Z'),
                        ('th-c','assistant','final_answer','2026-12-15T15:31:00Z');
                """)
            self.assertTrue(mod.check_cipher_engagement(db, 2)["wakeAgent"])
            with closing(sqlite3.connect(db)) as con, con:
                con.execute(
                    "INSERT INTO projection_thread_messages VALUES ('th-c','assistant','final_answer','2026-12-16T15:31:00Z')"
                )
            res = mod.check_cipher_engagement(db, 2)
            self.assertFalse(res["wakeAgent"])
            self.assertEqual(res["unanswered"], 2)
            with closing(sqlite3.connect(db)) as con, con:
                con.execute(
                    "INSERT INTO projection_thread_messages VALUES ('th-c','user',NULL,'2026-12-16T16:00:00Z')"
                )
            self.assertTrue(mod.check_cipher_engagement(db, 2)["wakeAgent"])

    def test_spider_counts_only_applied_companies(self):
        mod = load_mod()
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "spider.db"
            with closing(sqlite3.connect(db)) as con, con:
                con.executescript("""
                    CREATE TABLE ilan (ilan_id TEXT, platform TEXT, sirket TEXT, konum_acik TEXT);
                    CREATE TABLE basvuru (ilan_id TEXT, platform TEXT);
                    CREATE TABLE firma (ad TEXT, adres_guven TEXT);
                    INSERT INTO ilan VALUES ('1','kariyer','UnappliedCo','');
                    INSERT INTO ilan VALUES ('2','kariyer','InsufficientCo','');
                    INSERT INTO basvuru VALUES ('2','kariyer');
                    INSERT INTO firma VALUES ('InsufficientCo','yetersiz');
                """)
            res = mod.check_spider_addresses(db)
            self.assertFalse(res["wakeAgent"])
            self.assertEqual(res["pending"], 0)


if __name__ == "__main__":
    unittest.main()
