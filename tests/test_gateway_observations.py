from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import runpy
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
import modem_inventory  # noqa: E402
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
            aliases_path=self.aliases, coverage_path=self.coverage, collect_arp=kwargs.pop("collect_arp", False), **kwargs,
        )

    def test_dns_audit_requires_recent_timestamps_and_unambiguous_identity(self):
        self.scan(self.device)
        env = dict(PATH=f"{self.root}:{os.environ['PATH']}", REMOTE_DIR=str(self.root),
                   MODEM_INVENTORY_ENABLED="true", MODEM_INVENTORY_PATH=str(self.modem),
                   ENABLE_NETALERTX="false", PI_STATIC_IP="192.0.2.2", LAN_SUBNET_CIDR="192.0.2.0/24",
                   ADGUARD_DNS_COVERAGE_STATE_PATH=str(self.coverage), AGH_ADMIN_PASSWORD="fixture",
                   ADGUARD_COVERAGE_AUDIT_MODE="warn", FIXTURE=str(self.root))
        # Keep the real gateway's .env out of the fixture.
        (self.root / "scripts").mkdir()
        (self.root / "scripts/lib").symlink_to(LIB)
        for name, body in {
            "ip": 'cat "$FIXTURE/neighbors"',
            "curl": '''case "$*" in
  *control/login*) cat >/dev/null ;;
  *control/clients*) echo '{}' ;;
  *control/querylog*) cat "$FIXTURE/queries" ;;
  *) exit 1 ;;
esac''',
        }.items():
            tool = self.root / name
            tool.write_text("#!/bin/sh\n" + body + "\n")
            tool.chmod(0o700)
        ip, mac = self.device["ip"], self.device["mac"]

        def audit(times, extra=""):
            (self.root / "neighbors").write_text(
                f"{ip} dev eth0 lladdr {mac} REACHABLE\n{extra}")
            (self.root / "queries").write_text(json.dumps(
                {"data": [{"time": ts, "client": ip} for ts in times]}))
            subprocess.run(["bash", ROOT / "scripts/pi/audit-dns-coverage.sh"], env=env,
                           check=True, timeout=8, capture_output=True)
            return json.loads(self.coverage.read_text())

        now = self.now.isoformat()
        invalid = [None, self.now.replace(tzinfo=None).isoformat(),
                   (self.now + timedelta(seconds=60)).isoformat(), (self.now - timedelta(hours=1)).isoformat()]
        self.assertEqual(audit([now, now, *invalid])["using_pi_dns"], 0)
        other = "02:aa:bb:cc:dd:01"
        ignored = f"{ip} dev eth0 lladdr {other} FAILED\n{ip} dev docker0 lladdr {other} REACHABLE\n"
        self.assertEqual(audit([now] * 3, ignored)["verified_clients"], {ip: mac})
        self.scan(dict(self.device, mac=other))
        conflict = audit([now] * 3)
        self.assertEqual((conflict["status"], conflict["unverified_devices"], conflict["verified_clients"]),
                         ("unknown", 1, {}))

        # Recently departed device (in querylog, not in modem snapshot, ARP stale) -> not UNKNOWN_DEVICES
        self.scan(self.device)
        departed_ip = "192.0.2.55"
        (self.root / "neighbors").write_text(
            f"{ip} dev eth0 lladdr {mac} REACHABLE\n{departed_ip} dev eth0 lladdr 02:aa:bb:cc:dd:55 STALE\n"
        )
        (self.root / "queries").write_text(
            json.dumps({"data": [{"time": now, "client": ip}] * 3 + [{"time": now, "client": departed_ip}] * 4})
        )
        subprocess.run(["bash", ROOT / "scripts/pi/audit-dns-coverage.sh"], env=env, check=True, timeout=8, capture_output=True)
        dep_state = json.loads(self.coverage.read_text())
        self.assertEqual(dep_state["status"], "ok")

        # Direct-LAN Tailscale peers (IPv4 and IPv6 CurAddr) map 100.x queries to their LAN IPv4; DERP/offline ignored
        dev2 = {"mac": "02:aa:bb:cc:dd:ff", "ip": "192.0.2.13", "name": "Mini"}
        self.scan(self.device, dev2)
        (self.root / "neighbors").write_text(
            f"{ip} dev eth0 lladdr {mac} REACHABLE\n"
            f"192.0.2.13 dev eth0 lladdr 02:aa:bb:cc:dd:ff REACHABLE\n"
            f"2001:db8::13 dev eth0 lladdr 02:aa:bb:cc:dd:ff REACHABLE\n"
        )
        ts_tool = self.root / "tailscale"
        ts_tool.write_text(
            "#!/bin/sh\n"
            + "cat <<'JSON'\n"
            + json.dumps({
                "Peer": {
                    "p1": {"Online": True, "CurAddr": f"{ip}:41641", "TailscaleIPs": ["100.64.0.10"]},
                    "p2": {"Online": True, "CurAddr": "[2001:db8::13]:41641", "TailscaleIPs": ["100.64.0.11"]},
                    "p3": {"Online": False, "CurAddr": "", "TailscaleIPs": ["100.64.0.12"]},
                }
            })
            + "\nJSON\n"
        )
        ts_tool.chmod(0o700)
        (self.root / "queries").write_text(
            json.dumps({
                "data": [{"time": now, "client": "100.64.0.10"}] * 4
                + [{"time": now, "client": "100.64.0.11"}] * 4
                + [{"time": now, "client": "100.64.0.12"}] * 4
            })
        )
        subprocess.run(["bash", ROOT / "scripts/pi/audit-dns-coverage.sh"], env=env, check=True, timeout=8, capture_output=True)
        ts_state = json.loads(self.coverage.read_text())
        self.assertEqual((ts_state["status"], ts_state["using_pi_dns"], ts_state["coverage_percent"]), ("ok", 2, 100))
        self.assertEqual(ts_state["verified_clients"], {ip: mac, "192.0.2.13": "02:aa:bb:cc:dd:ff"})

        # Expired IPv6 NDP entry still resolves via 24h IPv6->MAC cache, and high traffic delta without DNS flags suspect
        dev2_base = dict(dev2, rx_bytes=1000, tx_bytes=1000)
        self.scan(self.device, dev2_base, seconds=-300)
        (self.root / "neighbors").write_text(
            f"{ip} dev eth0 lladdr {mac} REACHABLE\n"
            f"192.0.2.13 dev eth0 lladdr 02:aa:bb:cc:dd:ff REACHABLE\n"
        )
        (self.root / "queries").write_text(
            json.dumps({"data": [{"time": now, "client": ip}] * 3 + [{"time": now, "client": "2001:db8::13"}] * 4})
        )
        subprocess.run(["bash", ROOT / "scripts/pi/audit-dns-coverage.sh"], env=env, check=True, timeout=8, capture_output=True)
        cached_v6_state = json.loads(self.coverage.read_text())
        self.assertEqual((cached_v6_state["status"], cached_v6_state["using_pi_dns"], cached_v6_state["traffic_bypass_suspect_count"]), ("ok", 2, 0))

        dev2_heavy = dict(dev2, rx_bytes=20_000_000, tx_bytes=5_000_000)
        self.scan(self.device, dev2_heavy, seconds=-240)
        (self.root / "queries").write_text(json.dumps({"data": [{"time": now, "client": ip}] * 3}))
        # Even when ARP is STALE (no Pi ARP traffic), positive modem traffic delta must include device in active_ips
        (self.root / "neighbors").write_text(
            f"{ip} dev eth0 lladdr {mac} REACHABLE\n"
            f"192.0.2.13 dev eth0 lladdr 02:aa:bb:cc:dd:ff STALE\n"
        )
        res_traffic = subprocess.run(["bash", ROOT / "scripts/pi/audit-dns-coverage.sh"], env=env, check=True, timeout=8, capture_output=True, text=True)
        self.assertIn("[TRAFFIC_BYPASS_SUSPECT] 192.0.2.13", res_traffic.stdout)
        traffic_state = json.loads(self.coverage.read_text())
        self.assertEqual((traffic_state["status"], traffic_state["active_devices"], traffic_state["traffic_bypass_suspect_count"]), ("warn", 2, 1))

        # Re-running against the exact same modem snapshot must be idempotent (preserve traffic suspect count)
        subprocess.run(["bash", ROOT / "scripts/pi/audit-dns-coverage.sh"], env=env, check=True, timeout=8, capture_output=True)
        repeat_state = json.loads(self.coverage.read_text())
        self.assertEqual((repeat_state["status"], repeat_state["active_devices"], repeat_state["traffic_bypass_suspect_count"]), ("warn", 2, 1))

        # Newly joined device (online_duration_sec=10) must NOT inherit pre-join queries from prior IP owner
        dev2_new = dict(dev2, online_duration_sec=10)
        self.scan(self.device, dev2_new, seconds=-180)
        (self.root / "neighbors").write_text(
            f"{ip} dev eth0 lladdr {mac} REACHABLE\n"
            f"192.0.2.13 dev eth0 lladdr 02:aa:bb:cc:dd:ff REACHABLE\n"
        )
        old_q = (self.now - timedelta(seconds=400)).isoformat()
        (self.root / "queries").write_text(
            json.dumps({"data": [{"time": now, "client": ip}] * 3 + [{"time": old_q, "client": "192.0.2.13"}] * 4})
        )
        subprocess.run(["bash", ROOT / "scripts/pi/audit-dns-coverage.sh"], env=env, check=True, timeout=8, capture_output=True)
        prejoin_state = json.loads(self.coverage.read_text())
        self.assertEqual((prejoin_state["using_pi_dns"], prejoin_state["unverified_devices"]), (1, 1))

        # Old AdGuard /control/clients IPv6 record with different MAC must NOT be credited to current IPv4 owner
        self.scan(self.device, dev2, seconds=-120)
        (self.root / "curl").write_text(
            "#!/bin/sh\n"
            "case \"$*\" in\n"
            "  *control/login*) cat >/dev/null ;;\n"
            "  *control/clients*) echo '{\"clients\":[{\"ids\":[\"192.0.2.13\",\"2001:db8::999\",\"02:aa:bb:cc:dd:99\"]}]}' ;;\n"
            "  *control/querylog*) cat \"$FIXTURE/queries\" ;;\n"
            "  *) exit 1 ;;\n"
            "esac\n"
        )
        (self.root / "curl").chmod(0o700)
        (self.root / "queries").write_text(
            json.dumps({"data": [{"time": now, "client": ip}] * 3 + [{"time": now, "client": "2001:db8::999"}] * 4})
        )
        subprocess.run(["bash", ROOT / "scripts/pi/audit-dns-coverage.sh"], env=env, check=True, timeout=8, capture_output=True)
        mismatch_v6_state = json.loads(self.coverage.read_text())
        self.assertEqual((mismatch_v6_state["using_pi_dns"], mismatch_v6_state["unverified_devices"]), (1, 1))

        # Incomplete modem inventory (all_clients_complete=False) must return unknown, not ok
        self.scan(self.device, seconds=-60)
        m_partial = json.loads(self.modem.read_text())
        m_partial["collection"] = {"all_clients_complete": False}
        self.modem.write_text(json.dumps(m_partial))
        (self.root / "neighbors").write_text(f"{ip} dev eth0 lladdr {mac} REACHABLE\n")
        (self.root / "queries").write_text(json.dumps({"data": [{"time": now, "client": ip}] * 3}))
        subprocess.run(["bash", ROOT / "scripts/pi/audit-dns-coverage.sh"], env=env, check=True, timeout=8, capture_output=True)
        partial_state = json.loads(self.coverage.read_text())
        self.assertEqual(partial_state["status"], "unknown")

        # Malformed tailscale Peer shape must not crash; malformed querylog must overwrite stale state with unknown
        self.scan(self.device, seconds=-10)
        ts_tool.write_text("#!/bin/sh\necho '{\"Peer\":[{}]}'\n")
        ts_tool.chmod(0o700)
        subprocess.run(["bash", ROOT / "scripts/pi/audit-dns-coverage.sh"], env=env, check=True, timeout=8, capture_output=True)
        self.assertEqual(json.loads(self.coverage.read_text())["status"], "ok")

        (self.root / "queries").write_text("not-json")
        subprocess.run(["bash", ROOT / "scripts/pi/audit-dns-coverage.sh"], env=env, check=True, timeout=8, capture_output=True)
        bad_ql_state = json.loads(self.coverage.read_text())
        self.assertEqual(bad_ql_state["status"], "unknown")
        self.assertTrue(bad_ql_state.get("audit_error"))

        # AdGuard login failure (e.g. HTTP 429) must overwrite stale state with unknown + api_login_failed
        (self.root / "curl").write_text("#!/bin/sh\necho 429\nexit 0\n")
        (self.root / "curl").chmod(0o700)
        res_429 = subprocess.run(["bash", ROOT / "scripts/pi/audit-dns-coverage.sh"], env=env, timeout=8, capture_output=True)
        self.assertNotEqual(res_429.returncode, 0)
        failed_state = json.loads(self.coverage.read_text())
        self.assertEqual(failed_state["status"], "unknown")
        self.assertTrue(failed_state.get("api_login_failed"))

    def test_zte_local_dns_cli_fails_closed_on_unverified_result(self):
        import contextlib
        import importlib.util

        spec = importlib.util.spec_from_file_location("zte_h3600p", LIB / "zte-h3600p.py")
        zte = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(zte)
        for verification, expected_rc in (("verified", 0), ("mismatch", 1), ("uncertain", 1)):
            with (
                patch.object(zte, "ZteH3600P") as client_cls,
                patch.object(zte, "_modem_session_lock", return_value=contextlib.nullcontext()),
                patch.object(
                    sys,
                    "argv",
                    ["zte", "--action", "local-dns", "--dns1", "94.140.14.14", "--dns2", "94.140.15.15", "--username", "u", "--password", "p"],
                ),
            ):
                client_cls.return_value.set_local_dns.return_value = {
                    "dns1": "94.140.14.14",
                    "dns2": "94.140.15.15",
                    "domain": "local",
                    "verification": verification,
                }
                self.assertEqual(zte.main(), expected_rc)

    def test_paired_scans_compare_mac_sets_not_merged_totals_or_repeated_samples(self):
        self.scan(dict(self.device, band="5 GHz", rssi=-52), seconds=-30)
        with closing(sqlite3.connect(self.nax)) as db:
            db.executescript("""
                CREATE TABLE Online_History(scanDate);
                CREATE TABLE Devices(devMac,devLastIP,devName,devVendor,devPresentLastScan,devIsArchived);
                INSERT INTO Devices VALUES ('02:aa:bb:cc:dd:ee','192.0.2.88','Tablet','?',1,0);
                INSERT INTO Devices VALUES ('00:aa:bb:cc:dd:01','192.0.2.11','Other','?',1,0);
                INSERT INTO Devices VALUES ('00:aa:bb:cc:dd:02','192.0.2.13','Extra','?',1,0);
                INSERT INTO Devices VALUES ('00:aa:bb:cc:dd:03','192.0.2.14','Archived','?',1,1);
                INSERT INTO Online_History VALUES(datetime('now','-15 minutes'));
            """)
            self.assertEqual(self.sync()[0]["comparison_7d"]["scans"], 0, "timestamps too far apart")
            db.executescript("INSERT INTO Online_History VALUES(datetime('now','-1 minute'));")
            neighbor = dict(self.device, mac="00:aa:bb:cc:dd:01", ip="192.0.2.11", vendor="?")
            with patch.object(intel, "_collect_kernel_arp", return_value=([neighbor], True)):
                summary, _ = self.sync(collect_arp=True)
                self.assertEqual((summary["online_total"], summary["native_online"], summary["netalert_only_now"]),
                                 (3, 2, 1))
                self.assertEqual(summary["modem_evidence"]["rssi"], 1)
                self.assertEqual(summary["modem_evidence"]["band"], 1)
                comparison = summary["comparison_7d"]
                self.assertEqual(comparison, dict(scans=1, hours=1, reference_observations=3, modem_only=0,
                                                  netalert_only=2, missed_after_arp=1, modem_coverage_pct=33.33))
                self.assertEqual(self.sync(collect_arp=True)[0]["comparison_7d"], comparison)
            db.executescript("INSERT INTO Online_History VALUES(datetime('now','-10 seconds'));")
            self.assertEqual(self.sync()[0]["comparison_7d"], comparison, "same modem snapshot")
            self.scan(self.device, seconds=-5)
            self.assertEqual(self.sync()[0]["comparison_7d"]["scans"], 2)
            self.scan(self.device)
            self.assertEqual(self.sync()[0]["comparison_7d"]["scans"], 2, "same NetAlertX scan")
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("UPDATE coverage_scans SET scan_ts = scan_ts - 8*86400, modem_ts = modem_ts - 8*86400")
            db.commit()
        self.assertEqual(self.sync()[0]["comparison_7d"]["scans"], 1)
        with patch.object(intel, "_collect_netalert", side_effect=AssertionError("disabled source read")):
            summary, _ = self.sync(netalert_enabled=False)
        self.assertEqual((summary["online_total"], summary["netalert_only_now"], summary["comparison_7d"]), (1, -1, {}))
        self.assertEqual(hub.observations(self.root, self.root, True)["net_intel_netalert_missing"], 0)
        probes = runpy.run_path(str(LIB / "gateway-probes.py"))
        with patch.dict(os.environ, {"PI_GATEWAY_STATE_JSON": str(self.root / "state.json"),
                                     "ENABLE_NETALERTX": "false"}, clear=True):
            hosts, who, readable = probes["_who_home"]()
            self.assertEqual((hosts, who, readable), (1, "", None))
            metrics = probes["prom_lines"]({"hosts_online": hosts, "netalert_db_readable": readable})
            self.assertIn("pi_gateway_hosts_online 1\n", metrics)
            self.assertIn("pi_gateway_netalert_db_readable -1\n", metrics)

    def test_modem_only_report_uses_snapshot_without_disclosing_router_configuration(self):
        self.scan(self.device, seconds=-30)
        raw = json.loads(self.modem.read_text())
        raw["lan_dhcp"] = {"dns1": "192.0.2.2", "dns2": "192.0.2.1", "static_leases": [{"name": "private"}]}
        self.modem.write_text(json.dumps(raw))
        self.sync(pi_ip="192.0.2.2", netalert_enabled=False)
        report = intel.format_report(self.root / "network-intel-summary.json", self.db)
        self.assertIn("birincil DNS Pi", report)
        self.assertIn("ikincil DNS tanımlı", report)
        self.assertIn("DHCP rezervasyonu: 1", report)
        self.assertNotIn("private", report)
        self.assertNotIn("NetAlertX", report)
        public = json.dumps(hub.public_state(hub.observations(self.root, self.root, True)))
        for label in ("private", self.device["ip"], self.device["mac"], self.device["name"], "lan_dhcp"):
            self.assertNotIn(label, public)
        self.scan(self.device, seconds=-3600)
        self.sync(pi_ip="192.0.2.2", netalert_enabled=False)
        self.assertEqual(hub.observations(self.root, self.root, True)["net_intel_modem_missing"], 1)
        self.assertNotIn("birincil DNS", intel.format_report(self.root / "network-intel-summary.json", self.db))

    def test_jarvis_modem_report_is_offline_and_separates_dhcp_settings_from_dns_usage(self):
        systemctl = self.root / "systemctl"
        systemctl.write_text("#!/bin/sh\necho exit-code\n")
        systemctl.chmod(0o700)
        env = dict(PATH=f"{self.root}:{os.environ['PATH']}", REMOTE_DIR=str(self.root), PI_STATIC_IP="192.0.2.12",
                   MODEM_INVENTORY_PATH=str(self.modem), MODEM_INVENTORY_ENABLED="true")
        command = ["bash", ROOT / "scripts/pi/ops-report.sh", "--stdout", "modem"]
        for age, valid in ((5, True), (-5, False), (1200, False)):
            self.scan(self.device, dict(self.device, mac="00:aa:bb:cc:dd:01", active="false"), seconds=-age)
            raw = json.loads(self.modem.read_text())
            raw["lan_dhcp"] = {"dns1": env["PI_STATIC_IP"], "dns2": "0.0.0.0",
                               "pool_min": "192.0.2.10", "pool_max": "192.0.2.200",
                               "static_leases": [self.device], "lease_sec": 86400, "server_enable": True}
            self.modem.write_text(json.dumps(raw))
            report = subprocess.check_output(command, env=env, text=True, timeout=5)
            self.assertIn("Son eşitleme başarısız", report)
            check = subprocess.run([sys.executable, LIB / "modem_inventory.py", "check"], env=env, capture_output=True)
            self.assertEqual(check.returncode == 0, valid)
            self.assertEqual("ikincil DNS boş" in report, valid)
            self.assertEqual("adres rezervasyonu var" in report, valid)
            self.assertEqual("1 MAC kaydı" in report, valid)
            for label in (self.device["name"], self.device["ip"], self.device["mac"]):
                self.assertNotIn(label, report)
        env["MODEM_INVENTORY_ENABLED"] = "false"
        self.assertIn("kapalı", subprocess.check_output(command, env=env, text=True, timeout=5))

    def test_inventory_enqueues_without_starting_an_openbot_turn_per_stream(self):
        trap = self.root / "timeout"
        trap.write_text('#!/bin/sh\ntouch "$NOTIFY_OUTBOX_DIR/attempted-flush"\nexit 1\n')
        trap.chmod(0o700)
        outbox = self.root / "queue"
        for key in ("network-intel-new", "netalert-new-device"):
            subprocess.run(["bash", "-ec", 'source "$1"; openbot_notify_send "Test" HTML', "test",
                            LIB / "openbot-notify.sh"], check=True, timeout=5,
                           env=dict(PATH=f"{self.root}:{os.environ['PATH']}", NOTIFY_KEY=key,
                                    NOTIFY_OUTBOX_DIR=str(outbox)))
        self.assertFalse((outbox / "attempted-flush").exists())
        queued = [json.loads(p.read_text()) for p in outbox.glob("*.json")]
        self.assertEqual({item["key"] for item in queued}, {"network-intel-new", "netalert-new-device"})
        self.assertTrue(all(item["state"] == "pending" for item in queued))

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
        self.scan()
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
            con.executescript("INSERT INTO Online_History VALUES(datetime('now','-10 seconds'));")
            self.assertFalse(self.sync()[1], "NetAlertX owns this hardware MAC event")
            self.assertFalse(self.sync(netalert_enabled=False)[0]["source_fresh"])
            con.executescript("UPDATE Devices SET devPresentLastScan=0; INSERT INTO Online_History VALUES(datetime('now','+30 seconds'));")
            self.assertFalse(self.sync()[0]["source_fresh"])
            con.executescript("INSERT INTO Online_History VALUES(datetime('now'));")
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

    def test_modem_telemetry_flows_to_network_intel_prometheus_and_glance(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            modem_path = root / "modem.json"
            modem_path.write_text(json.dumps({
                "schema_version": 1,
                "source": "zte-h3600p",
                "fetched_at": datetime.now(timezone.utc).isoformat(),
                "system": {"model": "H3600P V9.0", "software_ver": "TTN.10", "cpu_pct": 4, "mem_pct": 21, "uptime_sec": 7200},
                "wan": {"conn_status": "Connected", "wantype": "PPPoE", "eth_speed_mbps": 1000, "eth_duplex": "Full",
                        "eth_rx_bytes": 104857600, "eth_tx_bytes": 10485760, "uptime_sec": 3600},
                "lan_ports": [{"port": "LAN1", "status": "Up", "speed_mbps": 1000}],
                "wifi": {"band_steering": True, "radios": [{"id": "DEV.WIFI.RD2", "band": "5GHz", "channel": 44, "bandwidth": "160MHz", "enabled": True}]},
                "security": {"wan_firewall": True, "anti_attack": True, "upnp_mappings": 0},
                "devices": [
                    {"mac": "aa:bb:cc:dd:ee:01", "ip": "192.0.2.10", "name": "Batu", "network": "WLAN",
                     "port": "SSID5", "band": "5GHz", "rssi": -64, "link_rate_mbps": 1201.0,
                     "rx_bytes": 4096, "tx_bytes": 2048, "online_duration_sec": 1200, "privacy_mac": False},
                    {"mac": "aa:bb:cc:dd:ee:02", "ip": "192.0.2.11", "name": "Mac", "network": "LAN",
                     "port": "LAN2", "online_duration_sec": 5000, "privacy_mac": False},
                ],
                "lan_dhcp": {"dns1": "192.0.2.2", "dns2": "0.0.0.0", "server_enable": True, "relay_enable": False,
                             "lease_sec": 86400, "pool_min": "192.0.2.2", "pool_max": "192.0.2.254",
                             "static_leases": [{"mac": "aa:bb:cc:dd:ee:09", "ip": "192.0.2.2", "name": "pi"}]},
            }))
            (root / "aliases.json").write_text(json.dumps({"aa:bb:cc:dd:ee:01": "Batu"}))
            summary_path, db_path, prom_path = root / "network-intel-summary.json", root / "net.db", root / "net.prom"
            summary, _ = intel.sync(
                db_path=db_path, summary_path=summary_path, prom_path=prom_path,
                modem_path=modem_path, netalert_db=root / "missing.db",
                aliases_path=root / "aliases.json", coverage_path=root / "cov.json",
                gateway_ip="192.0.2.1", pi_ip="192.0.2.2", lan_subnet="192.0.2.0/24",
                collect_arp=False, netalert_enabled=False,
            )
            self.assertEqual(summary["modem_telemetry"]["cpu_pct"], 4)
            self.assertEqual(summary["modem_telemetry"]["wan_up"], 1)
            self.assertEqual(summary["modem_telemetry"]["wifi_clients"], 1)
            self.assertEqual(summary["modem_telemetry"]["lan_clients"], 1)
            self.assertEqual(summary["modem_telemetry"]["wifi_rssi_min_dbm"], -64)
            prom_text = prom_path.read_text()
            self.assertIn("pi_gateway_modem_cpu_percent 4", prom_text)
            self.assertIn("pi_gateway_modem_wifi_rssi_min_dbm -64", prom_text)
            obs = hub.observations(root, root, True)
            self.assertEqual((obs["modem_wan_up"], obs["modem_cpu_pct"], obs["modem_wifi_rssi_min"]), (1, 4, -64))
            report = intel.format_report(summary_path, db_path)
            self.assertIn("5GHz -64 dBm 1201 Mbps", report)
            self.assertIn("LAN2", report)
            inv = modem_inventory.load_modem_inventory(str(modem_path))
            self.assertIn("H3600P V9.0", modem_inventory.modem_report(inv, "192.0.2.2"))
            self.assertIn("-64 dBm", modem_inventory.modem_clients_report(inv))

    def test_network_trust_and_log_digest_dedup(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            aliases = root / "aliases.json"
            intel.set_alias(aliases, "AA-BB-CC-DD-EE-01", "Batuhan-Mini")
            self.assertEqual(json.loads(aliases.read_text()), {"aa:bb:cc:dd:ee:01": "Batuhan-Mini"})
            intel.set_alias(aliases, "aa:bb:cc:dd:ee:01", None)
            self.assertEqual(json.loads(aliases.read_text()), {})
            with self.assertRaises(ValueError):
                intel.set_alias(aliases, "not-a-mac", "Bad")

            out, prom = root / "digest.json", root / "digest.prom"
            log_digest.collect(
                out_path=out,
                prom_path=prom,
                include_system=False,
                sample_lines=[
                    ("journald:systemd", "WARN /etc/systemd/system/x: Unknown key 'Foo' in section [Service]"),
                    ("journald:systemd", "WARN /etc/systemd/system/y: Unknown key 'Bar' in section [Service]"),
                    ("journald:pi-gateway-health", "ERROR FAIL adguard-rewrites-low(4)"),
                ],
            )
            rep = log_digest.format_report(out)
            self.assertIn("journald:systemd ×2", rep)
            self.assertIn("Systemd birim anahtarı uyarısı", rep)
            self.assertIn("AdGuard rewrite sayısı eksik", rep)
            self.assertEqual(rep.count("Systemd birim anahtarı uyarısı"), 1)
            self.assertEqual(log_digest._journal_source("2026-12-19T16:00:00+03:00 batu pi-gateway-health[12]: msg"), "journald:pi-gateway-health")
