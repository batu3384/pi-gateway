from contextlib import closing
from datetime import datetime, timezone
import importlib.util
import os
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]


def _load(name: str, rel: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


PO = _load("po_arch", "scripts/lib/personal-ops.py")
RC = _load("rc_arch", "scripts/lib/routine-check.py")
SYNC = _load("sync_arch", "scripts/pi/sync-fleet-routines.py")
OB = _load("broker_arch", "scripts/lib/ops-broker.py")
OUTBOX = _load("outbox_arch", "scripts/lib/notify-outbox.py")
FOPS = _load("fops_arch", "scripts/lib/fleet_ops.py")


class OpenBotArchitectureTests(unittest.TestCase):
    def test_handoff_reopen_due_change_owner_change_and_priority_downgrade(self):
        class FakeTransport:
            def __init__(self, st="completed"):
                self.calls = 0
                self.st = st

            def send(self, text, ident):
                self.calls += 1
                return f"del-{self.calls}"

            def status(self, did):
                return self.st

        # 1) Reopen after completion must create a new versioned handoff
        with tempfile.TemporaryDirectory() as tmp:
            with closing(PO.connect(Path(tmp) / "po.db")) as con:
                t0 = "2026-12-19T10:00:00Z"
                t1 = "2026-12-19T10:06:00Z"
                tid = PO.upsert_task(
                    con, title="Mülakat", source="gmail", source_ref="th-reopen",
                    owner_agent="spider", priority="high", category="interview",
                    due_at="2026-12-20T10:00:00Z", now_str=t0,
                )["task"]["task_id"]
                con.commit()
                tr = FakeTransport("completed")
                self.assertEqual(PO.dispatch_handoffs(con, lambda: tr, now_str=t0)["status"], "completed")
                self.assertEqual(tr.calls, 1)
                self.assertEqual(PO.dispatch_handoffs(con, lambda: tr, now_str=t1)["status"], "idle")

                PO.set_task_status(con, tid, "done", "ok", now_str=t1)
                PO.set_task_status(con, tid, "action_needed", "reopened", now_str=t1, reopen=True)
                con.commit()
                self.assertEqual(PO.dispatch_handoffs(con, lambda: tr, now_str=t1)["status"], "completed")
                self.assertEqual(tr.calls, 2)

                # 2) Rescheduled due_at must trigger an updated handoff
                PO.upsert_task(
                    con, title="Mülakat", source="gmail", source_ref="th-reopen",
                    owner_agent="spider", priority="high", category="interview",
                    due_at="2026-12-21T14:00:00Z", now_str=t1,
                )
                con.commit()
                self.assertEqual(PO.dispatch_handoffs(con, lambda: tr, now_str=t1)["status"], "completed")
                self.assertEqual(tr.calls, 3)

        # 3) Owner reassigned away from spider while retrying must obsolete pending handoff
        with tempfile.TemporaryDirectory() as tmp:
            with closing(PO.connect(Path(tmp) / "po.db")) as con:
                t0 = "2026-12-19T10:00:00Z"
                t1 = "2026-12-19T10:06:00Z"
                PO.upsert_task(
                    con, title="Mail", source="gmail", source_ref="th-own",
                    owner_agent="spider", priority="high", category="career", now_str=t0,
                )
                con.commit()
                tr = FakeTransport("failed")
                self.assertEqual(PO.dispatch_handoffs(con, lambda: tr, now_str=t0)["status"], "error")
                PO.upsert_task(
                    con, title="Mail", source="gmail", source_ref="th-own",
                    owner_agent="iron", priority="high", category="career", now_str=t1,
                )
                con.commit()
                tr.st = "completed"
                self.assertEqual(PO.dispatch_handoffs(con, lambda: tr, now_str=t1)["status"], "idle")
                self.assertEqual(tr.calls, 1)

        # 4) Priority downgraded to low while retrying must obsolete pending handoff
        with tempfile.TemporaryDirectory() as tmp:
            with closing(PO.connect(Path(tmp) / "po.db")) as con:
                t0 = "2026-12-19T10:00:00Z"
                t1 = "2026-12-19T10:06:00Z"
                PO.upsert_task(
                    con, title="Mail", source="gmail", source_ref="th-prio",
                    owner_agent="spider", priority="high", category="career", now_str=t0,
                )
                con.commit()
                tr = FakeTransport("failed")
                self.assertEqual(PO.dispatch_handoffs(con, lambda: tr, now_str=t0)["status"], "error")
                PO.upsert_task(
                    con, title="Mail", source="gmail", source_ref="th-prio",
                    owner_agent="spider", priority="low", category="career", now_str=t1,
                )
                con.commit()
                tr.st = "completed"
                self.assertEqual(PO.dispatch_handoffs(con, lambda: tr, now_str=t1)["status"], "idle")
                self.assertEqual(tr.calls, 1)

    def test_academic_cross_source_deduplication(self):
        with tempfile.TemporaryDirectory() as tmp:
            with closing(PO.connect(Path(tmp) / "po.db")) as con:
                now = "2026-12-19T10:00:00Z"
                due = "2026-12-22T11:00:00Z"
                r1 = PO.ingest_mail(
                    con, message_id="msg-acad-1", thread_id="th-acad-1",
                    sender="account@account.dijitaluniversiteplatformu.org",
                    subject="İstatistik Ödev 3", received_at=now,
                    category="academic", priority="high", routed_to="dijitaluni",
                    due_at=due, now_str=now,
                )
                # Same subject + due_at from DijitalÜni platform must merge into the SAME task_id
                r2 = PO.upsert_task(
                    con, title="İstatistik Ödev 3", source="dijitaluni",
                    source_ref="platform-odev-3", owner_agent="dijitaluni",
                    priority="high", category="academic", due_at=due, now_str=now,
                )
                con.commit()
                self.assertEqual(r1["task"]["task_id"], r2["task"]["task_id"])
                self.assertEqual(r2["task"]["source"], "dijitaluni")
                self.assertEqual(con.execute("SELECT count(*) FROM tasks").fetchone()[0], 1)
                self.assertEqual(len(PO.get_due_reminders(con, "2026-12-21T12:00:00Z")), 1)

    def test_execution_runs_proof_ledger(self):
        with tempfile.TemporaryDirectory() as tmp:
            with closing(PO.connect(Path(tmp) / "po.db")) as con:
                r1 = PO.record_run(
                    con, agent="spider", workflow="platform_sync", status="started",
                    run_id="run-sync-1", items_checked=10, items_verified=0, items_pending=10,
                    summary="Basladi token=secret123", now_str="2026-12-19T10:00:00Z",
                )
                self.assertIsNone(r1["finished_at"])
                self.assertNotIn("secret123", r1["summary"])
                r2 = PO.record_run(
                    con, agent="spider", workflow="platform_sync", status="verified",
                    run_id="run-sync-1", items_checked=10, items_verified=10, items_pending=0,
                    summary="6 platform tamam", now_str="2026-12-19T10:15:00Z",
                )
                con.commit()
                self.assertEqual(r2["status"], "verified")
                self.assertIsNotNone(r2["finished_at"])
                rows = PO.list_runs(con, agent="spider", limit=5)
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["items_verified"], 10)

    def test_spider_address_parity_across_all_three_tools(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sp = root / "spider.db"
            po = root / "po.db"
            now_ts = time.time()
            with closing(sqlite3.connect(sp)) as con, con:
                con.executescript("""
                    CREATE TABLE ilan (ilan_id TEXT, platform TEXT, sirket TEXT, konum_acik TEXT);
                    CREATE TABLE basvuru (ilan_id TEXT, platform TEXT, durum TEXT);
                    CREATE TABLE firma (ad TEXT, adres TEXT, adres_guven TEXT);
                    CREATE TABLE adres_deneme (ad TEXT, durum TEXT, son_deneme REAL);
                    CREATE TABLE tarama_kuyrugu (durum TEXT);
                    INSERT INTO ilan VALUES
                        ('1','kariyer','ActionableCo',''),
                        ('2','kariyer','ClosedCo',''),
                        ('3','kariyer','RecentMissCo',''),
                        ('4','kariyer','HasAddrCo',''),
                        ('5','kariyer','StaleMissCo','');
                    INSERT INTO basvuru VALUES
                        ('1','kariyer','basvuruldu'),
                        ('2','kariyer','basvuruldu'),
                        ('3','kariyer','basvuruldu'),
                        ('4','kariyer','basvuruldu'),
                        ('5','kariyer','basvuruldu');
                    INSERT INTO firma VALUES ('HasAddrCo','İstanbul Cad 1','dogrulanmis');
                """)
                con.execute("INSERT INTO adres_deneme VALUES ('ClosedCo','kapatildi',?)", (now_ts,))
                con.execute("INSERT INTO adres_deneme VALUES ('RecentMissCo','bulunamadi',?)", (now_ts - 3600,))
                con.execute("INSERT INTO adres_deneme VALUES ('StaleMissCo','bulunamadi',?)", (now_ts - 10 * 86400,))

            rc_res = RC.check_spider_addresses(sp, retry_days=7, now_ts=now_ts)
            fops_res = FOPS.collect_spider(sp, po)
            with closing(PO.connect(po)) as pcon:
                fr_res = PO.fleet_report(pcon, openbot_db=root / "no-ob.db", spider_db=sp)

            # ActionableCo + StaleMissCo = 2
            self.assertEqual(rc_res["pending"], 2)
            self.assertEqual(fops_res["actionable_address_companies"], 2)
            self.assertEqual(fr_res["spider"]["missing_applied_addresses"], 2)

    def test_priority_window_protects_tuesday_live_class_and_low_memory(self):
        # Tuesday 2026-12-22 14:15 Europe/Istanbul = 11:15 UTC
        tue_class = datetime(2026, 12, 22, 11, 15, tzinfo=timezone.utc)
        res = RC.check_priority_window(now=tue_class, min_avail_mib=350, mem_avail_mib=1200)
        self.assertFalse(res["wakeAgent"])
        self.assertEqual(res["reason"], "p0_live_class_window")

        wed_ok = datetime(2026, 12, 23, 11, 15, tzinfo=timezone.utc)
        self.assertTrue(RC.check_priority_window(now=wed_ok, min_avail_mib=350, mem_avail_mib=1200)["wakeAgent"])
        low_mem = RC.check_priority_window(now=wed_ok, min_avail_mib=350, mem_avail_mib=220)
        self.assertFalse(low_mem["wakeAgent"])
        self.assertEqual(low_mem["reason"], "host_memory_low")

    def test_sync_fleet_instruction_parity_detects_drift(self):
        with closing(sqlite3.connect(":memory:")) as con:
            con.executescript("""
                CREATE TABLE projection_agents (agent_id TEXT PRIMARY KEY, agent_json TEXT);
                CREATE TABLE projection_agent_routines (routine_id TEXT PRIMARY KEY, agent_id TEXT, name TEXT, instruction TEXT, active INTEGER);
                CREATE TABLE orchestration_events (sequence INTEGER, aggregate_id TEXT, event_type TEXT, payload_json TEXT);
                INSERT INTO projection_agents VALUES ('a1', '{"id":"a1","name":"Iron"}');
                INSERT INTO projection_agent_routines VALUES ('r1','a1','Sabah','new-instr',1), ('r2','a1','Aksam','same',1);
                INSERT INTO orchestration_events VALUES
                    (1,'r1','routine.updated','{"instruction":"old-instr"}'),
                    (2,'r2','routine.created','{"instruction":"same"}');
            """)
            p = SYNC.instruction_parity(con)
        self.assertEqual(p["checked"], 2)
        self.assertEqual(p["drifted_count"], 1)
        self.assertEqual(p["drifted"][0]["name"], "Sabah")

    def test_notify_outbox_appends_system_health_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sh = root / "system_health.md"
            sh.write_text("# system_health.md\n\n", encoding="utf-8")
            old_outbox = OUTBOX.OUTBOX
            old_env = os.environ.get("NOTIFY_SYSTEM_HEALTH_MD")
            try:
                OUTBOX.OUTBOX = root / "outbox"
                os.environ["NOTIFY_SYSTEM_HEALTH_MD"] = str(sh)
                OUTBOX.enqueue("watchdog-ram", "Heimdall · uyarı (otomatik bildirim)\nBellek yüksek\n\n• 92%")
                content = sh.read_text(encoding="utf-8")
                self.assertIn("`watchdog-ram`: Bellek yüksek — • 92%", content)
            finally:
                OUTBOX.OUTBOX = old_outbox
                if old_env is None:
                    os.environ.pop("NOTIFY_SYSTEM_HEALTH_MD", None)
                else:
                    os.environ["NOTIFY_SYSTEM_HEALTH_MD"] = old_env

    def test_ops_broker_allows_new_reports_and_fleet_journals(self):
        OB.REMOTE_DIR = "/home/pi/pi-gateway"
        for rep in (
            "internet", "overview", "fleet", "routines", "providers", "automation",
            "resources", "services", "incidents", "deliveries", "security",
            "spider", "dijitaluni", "audit",
        ):
            argv, is_act = OB.plan(["report", rep])
            self.assertFalse(is_act)
            self.assertEqual(argv[-2:], ["--stdout", rep])
        argv, is_act = OB.plan(["journal", "pi-personal-reminders.service", "40"])
        self.assertFalse(is_act)
        self.assertIn("pi-personal-reminders.service", argv)
        with self.assertRaises(ValueError):
            OB.plan(["report", "nonexistent"])

    def test_fleet_ops_parses_openbot_token_schema(self):
        with tempfile.TemporaryDirectory() as tmp:
            ob = Path(tmp) / "openbot.db"
            with closing(sqlite3.connect(ob)) as con, con:
                con.executescript("""
                    CREATE TABLE projection_agents (agent_id TEXT PRIMARY KEY, agent_json TEXT);
                    CREATE TABLE agent_usage_records (agent_id TEXT, provider TEXT, model TEXT, tokens_json TEXT, estimated_cost_usd REAL, occurred_at TEXT);
                    CREATE TABLE projection_deliveries (recipient_agent_id TEXT, status TEXT, created_at TEXT);
                    INSERT INTO projection_agents VALUES ('a1', '{"id":"a1","name":"Spider"}');
                    INSERT INTO agent_usage_records VALUES
                        ('a1','codex','gpt-5','{"uncachedInput":27530,"cachedInput":243584,"cacheCreation":100,"output":349}',NULL,datetime('now'));
                """)
            res = FOPS.collect_providers(ob)
            sp = res["by_agent"]["Spider"]
            self.assertEqual(sp["input_tokens"], 27530)
            self.assertEqual(sp["cache_tokens"], 243684)
            self.assertEqual(sp["output_tokens"], 349)


if __name__ == "__main__":
    unittest.main()
