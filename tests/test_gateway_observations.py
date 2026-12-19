from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "scripts/lib"
sys.path.insert(0, str(LIB))
import gateway_observations as hub  # noqa: E402
import log_digest  # noqa: E402
import network_intel as intel  # noqa: E402


class InventoryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = root = Path(tmp.name)
        self.db = root / "network-intel.db"
        self.modem = root / "modem.json"
        self.aliases = root / "aliases.json"
        self.nax = root / "nax.db"
        self.coverage = root / "dns.json"
        self.device = {"mac": "02:aa:bb:cc:dd:ee", "ip": "192.0.2.12", "name": "Laptop"}
        self.now = datetime.now(timezone.utc)

    def scan(self, *devices, seconds=0):
        self.modem.write_text(json.dumps({
            "schema_version": 1, "devices": devices,
            "fetched_at": (self.now + timedelta(seconds=seconds)).isoformat(),
        }))

    def sync(self, **kwargs):
        return intel.sync(
            db_path=self.db, summary_path=self.root / "network-intel-summary.json",
            prom_path=self.root / "ni.prom", netalert_db=self.nax, modem_path=self.modem,
            aliases_path=self.aliases, coverage_path=self.coverage, collect_arp=False, **kwargs,
        )

    def test_identity_dns_expiry_and_stale_observations(self):
        self.aliases.write_text(json.dumps({self.device["ip"]: "Old occupant"}))
        self.scan(self.device, seconds=-15)
        dns = {"status": "warn", "ts": self.now.isoformat(), "coverage_percent": 50,
               "active_devices": 2, "using_pi_dns": 1,
               "verified_clients": {self.device["ip"]: self.device["mac"]}}
        self.coverage.write_text(json.dumps(dns))
        self.assertEqual(self.sync()[0]["unknown_online"], 1)
        self.assertFalse(self.sync()[1], "reading the same snapshot twice is not persistence")
        with closing(sqlite3.connect(self.db)) as con:
            self.assertEqual(con.execute("SELECT dns_verified,seen_count FROM devices").fetchone(), (1, 1))
        self.coverage.write_text(json.dumps({**dns, "verified_clients": {self.device["ip"]: "02:00:00:00:00:01"}}))
        self.sync()
        with closing(sqlite3.connect(self.db)) as con:
            self.assertEqual(con.execute("SELECT dns_verified FROM devices").fetchone(), (0,))
        self.aliases.write_text(json.dumps({self.device["mac"].upper().replace(":", "-"): "Approved"}))
        dns["ts"] = (self.now - timedelta(days=1)).isoformat()
        self.coverage.write_text(json.dumps(dns))
        self.scan(self.device)
        self.assertEqual(self.sync()[0]["known_online"], 1)
        with closing(sqlite3.connect(self.db)) as con:
            self.assertEqual(con.execute("SELECT dns_verified FROM devices").fetchone(), (0,))
        self.scan(seconds=86400)
        state, _ = self.sync()
        self.assertFalse(state["source_fresh"])
        self.assertEqual((state["online_total"], state["stale_total"]), (0, 1))
        self.assertEqual(self.sync(lan_subnet="198.51.100.0/24")[0]["online_total"], 0)
        self.scan(seconds=1)
        self.sync(lan_subnet="198.51.100.0/24")
        with closing(sqlite3.connect(self.db)) as con:
            self.assertEqual(con.execute("SELECT state FROM devices").fetchone(), ("out_of_scope",))

    def test_timer_only_acknowledges_queued_batch(self):
        devices = [dict(self.device, mac=f"02:aa:bb:cc:dd:{i:02x}", ip=f"192.0.2.{i}") for i in range(1, 7)]
        self.scan(*devices, seconds=-30)
        self.sync()
        self.scan(*devices)
        self.assertEqual(len(self.sync()[1]), 6)
        lib, pi = self.root / "scripts/lib", self.root / "scripts/pi"
        lib.mkdir(parents=True)
        pi.mkdir()
        for name in ("network_intel.py", "modem_inventory.py", "gateway_observations.py", "env-file.sh"):
            shutil.copy2(LIB / name, lib)
        timer = pi / "netalert-new-device-notify.sh"
        shutil.copy2(ROOT / "scripts/pi" / timer.name, timer)
        (lib / "notify.sh").write_text(
            'notify_enabled() { return 0; }\nnotify_escape_html() { echo "$1"; }\n'
            'notify_message() { [[ "$NOTIFY_STRICT_RETURN" = 1 ]] || exit 9; return "$RESULT"; }\n'
        )
        for rc, remaining in ((2, 6), (1, 6), (0, 1), (0, 0)):
            env = dict(PATH=os.environ["PATH"], REMOTE_DIR=str(self.root), ENABLE_NETALERTX="false",
                       PI_GATEWAY_STATE_JSON=str(self.root / "state.json"), RESULT=str(rc))
            result = subprocess.run(["bash", str(timer)], env=env, capture_output=True, timeout=10)
            self.assertEqual(result.returncode, int(rc == 1), result.stderr)
            self.assertEqual(len(self.sync()[1]), remaining)

    def test_scan_history_and_disconnect_window(self):
        with closing(sqlite3.connect(self.nax)) as con:
            con.executescript("""
                CREATE TABLE Online_History(scanDate);
                CREATE TABLE Devices(devMac,devLastIP,devName,devVendor,devPresentLastScan,devIsArchived);
                INSERT INTO Devices VALUES ('00:aa:bb:cc:dd:ee','192.0.2.19','Phone','?',1,0);
                INSERT INTO Online_History VALUES(datetime('now','-2 hours'));
            """)
            self.assertFalse(self.sync()[0]["source_fresh"])
            con.executescript("INSERT INTO Online_History VALUES(datetime('now','-1 minute'));")
            self.assertEqual(self.sync()[0]["online_total"], 1)
            con.executescript("INSERT INTO Online_History VALUES(datetime('now'));")
            self.assertFalse(self.sync()[1], "NetAlertX owns this hardware MAC event")
            self.assertFalse(self.sync(netalert_enabled=False)[0]["source_fresh"])
            con.executescript("UPDATE Devices SET devPresentLastScan=0; INSERT INTO Online_History VALUES(datetime('now','+1 second'));")
        self.sync()
        with closing(sqlite3.connect(self.db)) as con:
            self.assertEqual(con.execute("SELECT disconnects_24h FROM devices").fetchone(), (1,))
            con.execute("UPDATE events SET ts='2020-01-01T00:00:00+00:00' WHERE kind='disconnected'")
            con.commit()
            self.sync()
            self.assertEqual(con.execute("SELECT disconnects_24h FROM devices").fetchone(), (0,))


class DashboardTests(unittest.TestCase):
    def test_dns_report_rejects_stale_future_and_contradictory_success(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "dns.json"
            env = dict(PATH=os.environ["PATH"], REMOTE_DIR=directory, ADGUARD_DNS_COVERAGE_STATE_PATH=str(path))
            now = datetime.now(timezone.utc)
            for age, pct, valid in [(20, 100, True), (1800, 100, False), (-60, 100, False), (20, 50, False)]:
                path.write_text(json.dumps({"status": "ok", "ts": (now - timedelta(seconds=age)).isoformat(),
                                            "active_devices": 2, "using_pi_dns": 2, "coverage_percent": pct}))
                text = subprocess.check_output(["bash", ROOT / "scripts/pi/ops-report.sh", "--stdout", "dns"],
                                               env=env, text=True, timeout=10)
                self.assertEqual("2/2" in text, valid, text)
                self.assertEqual("Güncel DNS kapsam kanıtı yok" in text, not valid, text)

    def test_dashboard_uses_watchdog_freshness_not_stale_success(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            prom = root / "pi_gateway_openbot.prom"
            prom.write_text("pi_openbot_active 1\npi_personal_ops_available 1\npi_personal_ops_gmail_ok 0\n"
                            'pi_openbot_agents_memory_bytes{kind="current"} 3145728\n')
            data = hub.observations(root, root, True)
            self.assertEqual((data["po_gmail_ok"], data["openbot_agents_mem_mib"]), (0, 3))
            os.utime(prom, (1, 1))
            data = hub.observations(root, root, True)
            self.assertEqual((data["openbot_active"], data["po_gmail_ok"], data["net_intel_online"]), (-1, -1, -1))
            data.update(who_home="private", last_ssd_incident={"detail": "private"})
            self.assertNotIn("private", json.dumps(hub.public_state(data)))

    def test_log_samples_stay_private_and_failed_collectors_are_visible(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            out = root / "log-digest.json"
            prom = root / "logs.prom"
            line = 'ERROR lookup dozzle {"password":"never expose this"}'
            log_digest.collect(out_path=out, prom_path=prom, sample_lines=[("docker:caddy", line)])
            self.assertNotIn("never expose", out.read_text())
            self.assertIn("Dozzle", log_digest.format_report(out))
            stale = json.loads(out.read_text())
            stale["ts"] = "2020-01-01T00:00:00+00:00"
            out.write_text(json.dumps(stale))
            self.assertEqual(log_digest.format_report(out), "Güncel hata özeti yok.")
            with patch.object(log_digest, "_run_lines", return_value=None):
                log_digest.collect(out_path=out, prom_path=prom)
            data = hub.observations(root, root, True)
            self.assertEqual((data["failed_units_count"], data["log_incomplete"]), (-1, 1))
