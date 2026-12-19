import contextlib
import importlib.util
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
METRICS_PATH = ROOT / "scripts/lib/openbot-metrics.py"

spec = importlib.util.spec_from_file_location("openbot_metrics", METRICS_PATH)
metrics = importlib.util.module_from_spec(spec)
spec.loader.exec_module(metrics)


class OpenBotMetricsTests(unittest.TestCase):
    def test_collect_zram_and_render_prometheus_zero_pii(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            zram = root / "zram0"
            zram.mkdir()
            (zram / "mm_stat").write_text("742776832 159279917 172662784 0 184664064 0 0 0 0\n", encoding="utf-8")
            zr = metrics.collect_zram(zram)
            self.assertAlmostEqual(zr["ratio"], 742776832 / 172662784, places=3)

            proc = root / "proc"
            for pid, comm, cmd, pss_kb, swap_kb in [
                (10, "openbot", b"/opt/OpenBot/app/openbot\x00", 300000, 10000),
                (11, "openbot", b"/opt/OpenBot/app/openbot --type=renderer --foo\x00", 900000, 1000),
                (12, "hermes", b"python3 -m hermes_cli.main\x00", 320000, 20000),
                (13, "devin", b"devin acp\x00", 80000, 5000),
                (14, "node", b"node /home/u/firecrawl-mcp\x00", 50000, 0),
            ]:
                p = proc / str(pid)
                p.mkdir(parents=True)
                (p / "cgroup").write_text("0::/system.slice/openbot.service/main\n", encoding="utf-8")
                (p / "comm").write_text(comm + "\n", encoding="utf-8")
                (p / "cmdline").write_bytes(cmd)
                (p / "smaps_rollup").write_text(f"0-1 ---p\nPss: {pss_kb} kB\nSwapPss: {swap_kb} kB\n", encoding="utf-8")

            procs = metrics.collect_processes("openbot.service", proc_root=proc)
            self.assertEqual(procs["count_by_role"]["renderer"], 1)
            self.assertEqual(procs["count_by_role"]["mcp"], 1)
            self.assertEqual(procs["max_renderer_pss"], 900000 * 1024)

            db = root / "openbot.db"
            con = sqlite3.connect(db)
            con.execute("create table projection_turns (turn_id text, status text, started_at text, completed_at text)")
            con.execute("insert into projection_turns values ('t1','running',datetime('now'),NULL)")
            con.execute("insert into projection_turns values ('t2','completed',datetime('now'),datetime('now'))")
            con.execute("insert into projection_turns values ('t3','failed',datetime('now'),datetime('now'))")
            con.execute("""insert into projection_turns values
                        ('old','completed',strftime('%Y-%m-%dT%H:%M:%SZ','now','-86401 seconds'),datetime('now')),
                        ('future','failed',strftime('%Y-%m-%dT%H:%M:%SZ','now','+2 hours'),datetime('now'))""")
            con.commit()
            con.close()
            turns = metrics.collect_turns(db)
            self.assertEqual(turns["available"], 1)
            self.assertEqual(metrics.collect_turns(root / "absent.db")["available"], 0)
            self.assertEqual(turns["running"], 1)
            self.assertEqual(turns["completed"], 1)
            self.assertEqual(turns["failed"], 1)

            cg = {
                "active": 1,
                "memory_current": 2000000000,
                "memory_peak": 2300000000,
                "memory_high": 2411724800,
                "memory_max": 2726297600,
                "swap_current": 400000000,
                "swap_max": 805306368,
                "main_memory_current": 1500000000,
                "agents_memory_current": 500000000,
                "ev_high": 10,
                "ev_max": 0,
                "ev_oom": 0,
                "ev_oom_kill": 0,
                "ev_swap_max": 0,
                "ev_swap_fail": 0,
                "pgmajfault": 123,
            }
            prom = metrics.render_prometheus(cg, zr, procs, turns, 1, 0.042)
            self.assertIn("pi_openbot_active 1", prom)
            self.assertIn('pi_openbot_proc_pss_bytes{role="renderer"} 921600000', prom)
            self.assertIn("pi_zram_compression_ratio 4.302", prom)
            self.assertNotIn("firecrawl", prom)
            self.assertNotIn("t1", prom)

            from datetime import datetime, timezone
            fresh_ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            po_db = root / "personal-ops.db"
            with contextlib.closing(sqlite3.connect(po_db)) as pcon, pcon:
                pcon.executescript(f"""
                    CREATE TABLE tasks(task_id TEXT, status TEXT);
                    CREATE TABLE reminder_outbox(id TEXT, state TEXT);
                    CREATE TABLE task_handoffs(id TEXT, state TEXT);
                    CREATE TABLE mail_ledger(message_id TEXT, state TEXT);
                    CREATE TABLE sync_state(key TEXT PRIMARY KEY, value TEXT);
                    INSERT INTO tasks VALUES ('t1','open'),('t2','done');
                    INSERT INTO reminder_outbox VALUES ('r1','pending');
                    INSERT INTO task_handoffs VALUES ('h1','pending');
                    INSERT INTO mail_ledger VALUES ('m1','raw_synced');
                    INSERT INTO sync_state VALUES ('gmail_last_ok_at','{fresh_ts}');
                """)
            po = metrics.collect_personal_ops(po_db)
            self.assertEqual(po["available"], 1)
            self.assertEqual(po["open_tasks"], 1)
            self.assertEqual(po["pending_deliveries"], 1)
            self.assertEqual(po["pending_handoffs"], 1)
            self.assertEqual(po["pending_raw_triage"], 1)
            self.assertEqual(po["gmail_ok"], 1)
            prom_po = metrics.render_prometheus(cg, zr, procs, turns, 1, 0.042, personal_ops=po)
            self.assertIn("pi_personal_ops_available 1", prom_po)
            self.assertIn("pi_personal_ops_pending_handoffs 1", prom_po)
            self.assertIn("pi_personal_ops_gmail_ok 1", prom_po)

    def test_grafana_heimdall_dashboard_is_valid_json(self):
        dash_path = ROOT / "config/grafana/provisioning/dashboards/json/heimdall-memory.json"
        data = json.loads(dash_path.read_text(encoding="utf-8"))
        self.assertEqual(data["uid"], "heimdall-memory")
        self.assertGreaterEqual(len(data["panels"]), 8)

    def test_collect_cgroup_reads_agents_subcgroup_metrics(self):
        with tempfile.TemporaryDirectory() as td:
            cdir = Path(td) / "openbot.service"
            agents = cdir / "agents"
            (cdir / "main").mkdir(parents=True)
            agents.mkdir(parents=True)
            (cdir / "memory.current").write_text("1300000000\n", encoding="utf-8")
            (cdir / "memory.peak").write_text("2400000000\n", encoding="utf-8")
            (cdir / "memory.high").write_text("2411724800\n", encoding="utf-8")
            (cdir / "memory.max").write_text("2726297600\n", encoding="utf-8")
            (cdir / "memory.swap.current").write_text("400000000\n", encoding="utf-8")
            (cdir / "memory.swap.max").write_text("805306368\n", encoding="utf-8")
            (cdir / "memory.events").write_text("high 10\nmax 0\noom 0\noom_kill 0\n", encoding="utf-8")
            (cdir / "memory.swap.events").write_text("max 0\nfail 0\n", encoding="utf-8")
            (cdir / "memory.stat").write_text("pgmajfault 55\n", encoding="utf-8")
            (cdir / "main/memory.current").write_text("600000000\n", encoding="utf-8")
            (agents / "memory.current").write_text("700000000\n", encoding="utf-8")
            (agents / "memory.peak").write_text("1650000000\n", encoding="utf-8")
            (agents / "memory.max").write_text("1652555776\n", encoding="utf-8")
            (agents / "memory.swap.current").write_text("200000000\n", encoding="utf-8")
            (agents / "memory.swap.max").write_text("1073737728\n", encoding="utf-8")
            (agents / "memory.stat").write_text("anon 180000000\nfile 420000000\nshmem 1024\n", encoding="utf-8")
            (agents / "memory.events.local").write_text("high 0\nmax 9391\noom 0\noom_kill 4\n", encoding="utf-8")
            cg = metrics.collect_cgroup("openbot.service", cgroup_root=Path(td))
            self.assertEqual(cg["agents_memory_max"], 1652555776)
            self.assertEqual(cg["agents_ev_max"], 9391)
            self.assertEqual(cg["agents_ev_oom_kill"], 4)
            prom = metrics.render_prometheus(
                cg,
                {"orig_bytes": 0, "compr_bytes": 0, "mem_total_bytes": 0, "ratio": 0.0},
                {"pss_by_role": {r: 0 for r in metrics.ROLE_ORDER}, "swap_by_role": {r: 0 for r in metrics.ROLE_ORDER}, "count_by_role": {r: 0 for r in metrics.ROLE_ORDER}, "max_renderer_pss": 0},
                {"available": 0, "running": 0, "completed": 0, "failed": 0, "interrupted": 0},
                1,
                0.01,
            )
            self.assertIn('pi_openbot_agents_memory_bytes{kind="max"} 1652555776', prom)
            self.assertIn('pi_openbot_agents_cgroup_events_total{event="oom_kill"} 4', prom)


if __name__ == "__main__":
    unittest.main()
