import importlib.util
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GUARD_PATH = ROOT / "scripts/lib/openbot-renderer-guard.py"

spec = importlib.util.spec_from_file_location("openbot_renderer_guard", GUARD_PATH)
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)

MIB = guard.MIB


def _make_proc(
    root: Path,
    pid: int,
    comm: str,
    cgroup: str,
    raw_cmdline: bytes,
    rss_mb: int,
    pss_mb: int | None = None,
    starttime: str = "12345",
) -> None:
    p = root / str(pid)
    p.mkdir(parents=True, exist_ok=True)
    (p / "comm").write_text(comm + "\n", encoding="utf-8")
    (p / "cgroup").write_text(cgroup + "\n", encoding="utf-8")
    (p / "cmdline").write_bytes(raw_cmdline)
    (p / "status").write_text(f"Name:\t{comm}\nVmRSS:\t{rss_mb * 1024} kB\n", encoding="utf-8")
    if pss_mb is not None:
        (p / "smaps_rollup").write_text(
            f"0000-ffff ---p 00000000 00:00 0 [rollup]\nRss:\t{rss_mb * 1024} kB\nPss:\t{pss_mb * 1024} kB\n",
            encoding="utf-8",
        )
    stat_fields = ["S"] + ["0"] * 18 + [starttime, "0"]
    (p / "stat").write_text(f"{pid} ({comm}) " + " ".join(stat_fields) + "\n", encoding="utf-8")


class OpenBotRendererGuardTests(unittest.TestCase):
    def test_scan_matches_both_nul_and_space_delimited_electron_cmdline_and_prefers_pss(self):
        with tempfile.TemporaryDirectory() as td:
            proc = Path(td)
            cg = "0::/system.slice/openbot.service/main"
            _make_proc(proc, 100, "openbot", cg, b"/opt/OpenBot/app/openbot\x00--password-store=gnome-libsecret\x00", 400)
            _make_proc(proc, 101, "openbot", cg, b"/opt/OpenBot/app/openbot --type=gpu-process --foo\x00", 900)
            _make_proc(proc, 102, "openbot", cg, b"/opt/OpenBot/app/openbot --type=utility\x00", 900)
            _make_proc(proc, 103, "devin", "0::/system.slice/openbot.service/agents", b"devin acp --type=renderer\x00", 950)
            _make_proc(proc, 104, "openbot", "0::/user.slice/other.service", b"/opt/OpenBot/app/openbot --type=renderer\x00", 950)
            # Real Electron Linux format: single NUL-terminated space-separated string
            _make_proc(
                proc,
                200,
                "openbot",
                cg,
                b"/opt/OpenBot/app/openbot --type=renderer --enable-sandbox\x00",
                rss_mb=980,
                pss_mb=910,
                starttime="555",
            )
            # Standard NUL-separated argv format without smaps_rollup (VmRSS fallback)
            _make_proc(
                proc,
                201,
                "openbot",
                cg,
                b"/opt/OpenBot/app/openbot\x00--type=renderer\x00--enable-sandbox\x00",
                rss_mb=320,
                pss_mb=None,
                starttime="777",
            )

            found = guard.scan_renderers(proc_root=proc)
            self.assertEqual(found, [(200, 910 * MIB, "555"), (201, 320 * MIB, "777")])

    def test_select_victim_respects_active_turns_pressure_persistence_and_pid_reuse(self):
        s1 = [(200, 900 * MIB, "555"), (201, 300 * MIB, "777")]
        s2_same = [(200, 910 * MIB, "555"), (201, 300 * MIB, "777")]
        s2_reused = [(200, 910 * MIB, "999"), (201, 300 * MIB, "777")]
        s2_dropped = [(200, 400 * MIB, "555"), (201, 300 * MIB, "777")]

        # Active or unknown turns -> never kill
        self.assertIsNone(
            guard.select_victim(2200 * MIB, 700 * MIB, s1, s2_same, 2100 * MIB, 640 * MIB, 800 * MIB, active_turns=True)
        )
        self.assertIsNone(
            guard.select_victim(2200 * MIB, 700 * MIB, s1, s2_same, 2100 * MIB, 640 * MIB, 800 * MIB, active_turns=None)
        )
        # No cgroup pressure -> never kill
        self.assertIsNone(
            guard.select_victim(1500 * MIB, 300 * MIB, s1, s2_same, 2100 * MIB, 640 * MIB, 800 * MIB, active_turns=False)
        )
        # PID reused (starttime changed) -> never kill
        self.assertIsNone(
            guard.select_victim(2200 * MIB, 700 * MIB, s1, s2_reused, 2100 * MIB, 640 * MIB, 800 * MIB, active_turns=False)
        )
        # Transient spike dropped -> never kill
        self.assertIsNone(
            guard.select_victim(2200 * MIB, 700 * MIB, s1, s2_dropped, 2100 * MIB, 640 * MIB, 800 * MIB, active_turns=False)
        )
        # Persistent leak while idle under pressure -> select single worst renderer
        self.assertEqual(
            guard.select_victim(2150 * MIB, 0, s1, s2_same, 2100 * MIB, 640 * MIB, 800 * MIB, active_turns=False),
            (200, 910 * MIB, "555"),
        )

    def test_ssot_memory_dropin_and_sysctl_match(self):
        dropin = (ROOT / "host/systemd/openbot.service.d/pi-gateway.conf").read_text(encoding="utf-8")
        setup = (ROOT / "scripts/pi/setup-openbot-native-server.sh").read_text(encoding="utf-8")
        sysctl = (ROOT / "host/sysctl/99-pi-gateway.conf").read_text(encoding="utf-8")
        for line in (
            "MemoryHigh=2300M",
            "MemoryMax=2600M",
            "MemorySwapMax=768M",
            "OOMScoreAdjust=300",
            "Environment=TMPDIR=/mnt/ssd/openbot-native/tmp",
            "Environment=TMP=/mnt/ssd/openbot-native/tmp",
            "Environment=TEMP=/mnt/ssd/openbot-native/tmp",
        ):
            self.assertIn(line, dropin)
            self.assertIn(line, setup)
        self.assertIn("vm.swappiness = 60", sysctl)

    def test_watchdog_offloads_quick_check_and_health_supervises_watchdog(self):
        watchdog = (ROOT / "scripts/pi/pi-fleet-watchdog.sh").read_text(encoding="utf-8")
        maint = (ROOT / "scripts/pi/pi-fleet-maintenance.sh").read_text(encoding="utf-8")
        maint_timer = (ROOT / "host/systemd/pi-fleet-maintenance.timer").read_text(encoding="utf-8")
        health = (ROOT / "scripts/pi/health-check.sh").read_text(encoding="utf-8")
        code_lines = [ln for ln in watchdog.splitlines() if not ln.lstrip().startswith("#")]
        self.assertFalse(any("PRAGMA quick_check" in ln for ln in code_lines))
        self.assertIn("PRAGMA quick_check(1)", maint)
        self.assertIn("ssd-maint.lock", maint)
        self.assertIn("fleet-shared-rotate.sh", maint)
        self.assertIn("04:15:00", maint_timer)
        self.assertIn("pi-fleet-|pi-personal-", health)
        self.assertIn("watchdog-heartbeat.txt", health)

    def test_openbot_metrics_gmail_staleness_and_watchdog_heartbeat(self):
        import sqlite3
        from datetime import datetime, timezone

        mspec = importlib.util.spec_from_file_location("openbot_metrics", ROOT / "scripts/lib/openbot-metrics.py")
        metrics = importlib.util.module_from_spec(mspec)
        mspec.loader.exec_module(metrics)

        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "personal-ops.db"
            con = sqlite3.connect(db)
            con.executescript(
                """
                CREATE TABLE tasks (id TEXT PRIMARY KEY, status TEXT);
                CREATE TABLE reminder_outbox (id TEXT PRIMARY KEY, state TEXT);
                CREATE TABLE task_handoffs (id TEXT PRIMARY KEY, state TEXT);
                CREATE TABLE mail_ledger (id TEXT PRIMARY KEY, state TEXT);
                CREATE TABLE sync_state (key TEXT PRIMARY KEY, value TEXT);
                INSERT INTO sync_state VALUES ('gmail_sync_mode', 'mcp');
                INSERT INTO sync_state VALUES ('gmail_last_ok_at', '2026-12-18T10:00:00Z');
                """
            )
            con.commit()
            con.close()

            fresh = metrics.collect_personal_ops(db, now=datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc))
            stale = metrics.collect_personal_ops(db, now=datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc))
            self.assertEqual(fresh["gmail_ok"], 1)
            self.assertEqual(stale["gmail_ok"], 0)

            hb = Path(td) / "watchdog-heartbeat.txt"
            hb.write_text("2026-12-18T12:00:00Z\n", encoding="utf-8")
            self.assertGreaterEqual(metrics.collect_watchdog_age(hb), 0)
            self.assertEqual(metrics.collect_watchdog_age(Path(td) / "missing.txt"), -1)


if __name__ == "__main__":
    unittest.main()
