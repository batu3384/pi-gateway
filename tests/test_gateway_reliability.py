import importlib.util
import json
import os
from pathlib import Path
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "scripts/lib"
sys.path.insert(0, str(LIB))


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, LIB / filename)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


zte = _load("zte_h3600p_rel", "zte-h3600p.py")
ni = _load("network_intel_rel", "network_intel.py")
quake = _load("quake_alert_rel", "quake-alert.py")
outbox = _load("notify_outbox_rel", "notify-outbox.py")
probes = _load("gateway_probes_rel", "gateway-probes.py")
obs = _load("gateway_observations_rel", "gateway_observations.py")


class GatewayReliabilityTests(unittest.TestCase):
    def test_zte_active_zero_never_becomes_active(self):
        xml = """<ajax_response_xml_root>
          <OBJ_WLAN_AD_ID><Instance>
            <ParaName>MACAddress</ParaName><ParaValue>aa:bb:cc:dd:ee:01</ParaValue>
            <ParaName>IPAddress</ParaName><ParaValue>192.0.2.20</ParaValue>
            <ParaName>HostName</ParaName><ParaValue>Phone</ParaValue>
            <ParaName>Active</ParaName><ParaValue>0</ParaValue>
          </Instance></OBJ_WLAN_AD_ID>
          <OBJ_LAN_DEV_ID><Instance>
            <ParaName>MACAddress</ParaName><ParaValue>aa:bb:cc:dd:ee:02</ParaValue>
            <ParaName>IPAddress</ParaName><ParaValue>192.0.2.21</ParaValue>
            <ParaName>HostName</ParaName><ParaValue>TV</ParaValue>
            <ParaName>Active</ParaName><ParaValue>0</ParaValue>
          </Instance></OBJ_LAN_DEV_ID>
        </ajax_response_xml_root>"""
        parsed = zte.parse_response(xml, "wifi")
        self.assertEqual(len(parsed), 2)
        self.assertTrue(all(d.get("active") is False for d in parsed))

    def test_dhcp_reservation_precheck_blocks_invalid_or_conflicting_ips(self):
        client = zte.ZteH3600P("http://10.20.30.1", "user", "pass", timeout=1)
        # Infrastructure IP, out-of-subnet IP, and broadcast IP rejected before any network call
        for bad_ip in ("10.20.30.1", "10.20.30.2", "172.16.0.50", "10.20.30.255"):
            with self.assertRaises(zte.AdapterError):
                client.add_dhcp_reservation(
                    "aa:bb:cc:dd:ee:01", bad_ip, "TestDev",
                    lan_subnet="10.20.30.0/24", gateway_ip="10.20.30.1", pi_ip="10.20.30.2",
                )
        # Existing reservation conflict detection (mocked read-only modem calls)
        existing_xml = """<ajax_response_xml_root><Instance>
            <ParaName>MACAddr</ParaName><ParaValue>11:22:33:44:55:66</ParaValue>
            <ParaName>IPAddr</ParaName><ParaValue>10.20.30.50</ParaValue>
        </Instance></ajax_response_xml_root>"""
        with patch.object(client, "open_view", return_value=("", "tok")), \
             patch.object(client, "menu_data", return_value=existing_xml):
            with self.assertRaises(zte.AdapterError):
                client.add_dhcp_reservation(
                    "aa:bb:cc:dd:ee:01", "10.20.30.50", "Conflict",
                    lan_subnet="10.20.30.0/24", gateway_ip="10.20.30.1", pi_ip="10.20.30.2",
                )
            # Same MAC+IP returns already_exists idempotently without writing
            res = client.add_dhcp_reservation(
                "11:22:33:44:55:66", "10.20.30.50", "Existing",
                lan_subnet="10.20.30.0/24", gateway_ip="10.20.30.1", pi_ip="10.20.30.2",
            )
            self.assertEqual(res["verification"], "already_exists")

    def test_partial_modem_scan_preserves_wifi_online_without_false_disconnect(self):
        from datetime import datetime, timezone

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / "ni.db"
            summary_path = root / "summary.json"
            prom_path = root / "ni.prom"
            modem_path = root / "modem.json"
            now_iso = datetime.now(timezone.utc).isoformat()
            modem_path.write_text(json.dumps({
                "schema_version": 1,
                "source": "zte-h3600p",
                "fetched_at": now_iso,
                "devices": [
                    {"ip": "192.0.2.30", "mac": "aa:bb:cc:dd:ee:30", "name": "Phone", "active": True, "network": "WLAN", "band": "5GHz", "rssi": -55},
                    {"ip": "192.0.2.31", "mac": "aa:bb:cc:dd:ee:31", "name": "NAS", "active": True, "network": "LAN", "port": "LAN1"},
                ],
                "collection": {"wifi": {"complete": True}, "lan": {"complete": True}},
                "wan": {"conn_status": "Connected", "eth_rx_bytes": 1_000_000, "eth_tx_bytes": 200_000},
            }), encoding="utf-8")
            s1, _ = ni.sync(
                db_path=db, summary_path=summary_path, prom_path=prom_path,
                modem_path=modem_path, netalert_db=root / "missing.db",
                coverage_path=root / "coverage.json",
                gateway_ip="192.0.2.1", pi_ip="192.0.2.2", lan_subnet="192.0.2.0/24",
                collect_arp=False, netalert_enabled=False, modem_enabled=True,
                aliases_path=root / "aliases.json",
            )
            self.assertEqual(s1["online_total"], 2)

            # Now Wi-Fi query fails while LAN succeeds — Wi-Fi device must NOT falsely disconnect!
            modem_path.write_text(json.dumps({
                "schema_version": 1,
                "source": "zte-h3600p",
                "fetched_at": datetime.now(timezone.utc).isoformat(),
                "devices": [
                    {"ip": "192.0.2.31", "mac": "aa:bb:cc:dd:ee:31", "name": "NAS", "active": True, "network": "LAN", "port": "LAN1"},
                ],
                "collection": {"wifi": {"complete": False}, "lan": {"complete": True}},
                "wan": {"conn_status": "Connected", "eth_rx_bytes": 3_500_000, "eth_tx_bytes": 700_000},
            }), encoding="utf-8")
            s2, _ = ni.sync(
                db_path=db, summary_path=summary_path, prom_path=prom_path,
                modem_path=modem_path, netalert_db=root / "missing.db",
                coverage_path=root / "coverage.json",
                gateway_ip="192.0.2.1", pi_ip="192.0.2.2", lan_subnet="192.0.2.0/24",
                collect_arp=False, netalert_enabled=False, modem_enabled=True,
                aliases_path=root / "aliases.json",
            )
            from contextlib import closing
            import sqlite3
            self.assertFalse(s2["sources"]["modem_complete"])
            self.assertEqual(s2["stale_total"], 1)
            with closing(sqlite3.connect(db)) as con:
                disc, obs_st = con.execute(
                    "SELECT disconnects_24h, state FROM devices WHERE mac = ?",
                    ("aa:bb:cc:dd:ee:30",),
                ).fetchone()
            self.assertEqual(disc, 0)
            self.assertEqual(obs_st, "stale_source")
            # WAN traffic delta accurately recorded (+2.5 MB rx, +0.5 MB tx)
            self.assertEqual(s2["wan_traffic"]["today_rx_bytes"], 2_500_000)
            self.assertEqual(s2["wan_traffic"]["today_tx_bytes"], 500_000)

    def test_alias_corrupt_json_refuses_overwrite_and_mac_normalization_works(self):
        with tempfile.TemporaryDirectory() as tmp:
            alias_file = Path(tmp) / "aliases.json"
            alias_file.write_text("{broken json", encoding="utf-8")
            with self.assertRaises(ValueError):
                ni.set_alias(alias_file, "aa:bb:cc:dd:ee:01", "Laptop")
            self.assertEqual(alias_file.read_text(encoding="utf-8"), "{broken json")

            # Hyphenated MAC stored on disk can be removed via colon MAC
            alias_file.write_text(json.dumps({"AA-BB-CC-DD-EE-01": "Laptop", "11:22:33:44:55:66": "Phone"}), encoding="utf-8")
            remaining = ni.set_alias(alias_file, "aa:bb:cc:dd:ee:01", None)
            self.assertEqual(remaining, {"11:22:33:44:55:66": "Phone"})

    def test_quake_total_outage_returns_nonzero_and_writes_unavailable_prom(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state_path = root / "quake-state.json"
            prom_path = root / "pi_gateway_quake.prom"
            with patch.object(quake, "STATE_PATH", state_path), \
                 patch.object(quake, "fetch_afad", side_effect=TimeoutError("afad timeout")), \
                 patch.object(quake, "fetch_kandilli", side_effect=TimeoutError("kandilli timeout")), \
                 patch.dict(os.environ, {"QUAKE_PROM_PATH": str(prom_path)}), \
                 patch.object(sys, "argv", ["quake-alert.py"]):
                rc = quake.main()
            self.assertEqual(rc, 1)
            state = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(state["health"]["status"], "unavailable")
            prom_txt = prom_path.read_text(encoding="utf-8")
            self.assertIn("pi_gateway_quake_sources_ok 0", prom_txt)
            self.assertIn("pi_gateway_quake_status 3", prom_txt)

    def test_notify_outbox_tracks_expired_losses_persistently(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            box = root / "outbox"
            prom = root / "outbox.prom"
            with patch.object(outbox, "OUTBOX", box), \
                 patch.object(outbox, "MAX_AGE_SEC", 10), \
                 patch.dict(os.environ, {"NOTIFY_OUTBOX_PROM_PATH": str(prom)}):
                item_id = outbox.enqueue("test-expired", "old alert")
                rec_path = box / f"{item_id}.json"
                rec = json.loads(rec_path.read_text(encoding="utf-8"))
                rec["created"] = time.time() - 600
                rec_path.write_text(json.dumps(rec), encoding="utf-8")
                self.assertEqual(outbox.flush(), 0)
                # Ensure no stray *.json stats file exists inside outbox
                self.assertEqual(list(box.glob("*.json")), [])
                stats = outbox._load_stats()
                self.assertEqual(stats["enqueued"], 1)
                self.assertEqual(stats["expired"], 1)
                self.assertIn("test-expired", stats["last_expired_keys"])
                self.assertIn("pi_gateway_notify_outbox_expired_total 1", prom.read_text(encoding="utf-8"))

    def test_dns_probe_rejects_empty_noerror_and_internet_quality_classifier(self):
        # Start local UDP responder that returns NOERROR with ANCOUNT=0
        srv = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        srv.bind(("127.0.0.1", 0))
        port = srv.getsockname()[1]

        def serve_once():
            srv.settimeout(2.0)
            try:
                data, addr = srv.recvfrom(512)
                tid = struct.unpack("!H", data[:2])[0]
                # QR=1 (0x8180), QDCOUNT=1, ANCOUNT=0!
                resp = struct.pack("!HHHHHH", tid, 0x8180, 1, 0, 0, 0) + data[12:]
                srv.sendto(resp, addr)
            finally:
                srv.close()

        t = threading.Thread(target=serve_once, daemon=True)
        t.start()
        orig_sendto = socket.socket.sendto

        def redirect_port(self_sock, data, addr):
            return orig_sendto(self_sock, data, (addr[0], port))

        with patch.object(socket.socket, "sendto", redirect_port):
            self.assertEqual(probes._dns_query_ms("127.0.0.1", "example.com", timeout=1.0), -1)
        t.join(timeout=2.0)

        # Internet Quality classification checks
        self.assertEqual(probes.classify_internet_quality(dns_ms=2, gateway_ms=1, wan_ms=12, wan_ok=2, wan_total=2), ("ok", 1))
        self.assertEqual(probes.classify_internet_quality(dns_ms=-1, gateway_ms=1, wan_ms=12, wan_ok=2, wan_total=2), ("dns_issue", 2))
        self.assertEqual(probes.classify_internet_quality(dns_ms=-1, gateway_ms=-1, wan_ms=-1, wan_ok=0, wan_total=2), ("lan_issue", 3))
        self.assertEqual(probes.classify_internet_quality(dns_ms=-1, gateway_ms=1, wan_ms=-1, wan_ok=0, wan_total=2), ("wan_down", 4))
        # Single external target failure must NOT escalate to wan_down
        self.assertEqual(probes.classify_internet_quality(dns_ms=2, gateway_ms=1, wan_ms=15, wan_ok=1, wan_total=2), ("isp_degraded", 5))

    def test_backup_passport_observations_detect_pending_sync(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "last-local-snapshot.json").write_text(json.dumps({"snapshot_id": "020c2024"}), encoding="utf-8")
            (root / "last-offsite-snapshot.json").write_text(json.dumps({"snapshot_id": "a04ced2f"}), encoding="utf-8")
            (root / "last-restore-drill.json").write_text(json.dumps({"snapshot_id": "a04ced2f", "passed": True}), encoding="utf-8")
            with patch.dict(os.environ, {"VM_QUERY_URL": ""}):
                data = obs.observations(root, root, watch=False)
            self.assertEqual(data["backup_pi_snapshot_id"], "020c2024")
            self.assertEqual(data["backup_mac_snapshot_id"], "a04ced2f")
            self.assertEqual(data["backup_drill_snapshot_id"], "a04ced2f")
            self.assertEqual(data["backup_sync_pending"], 1)
            self.assertEqual(data["backup_drill_matches_mac"], 1)


if __name__ == "__main__":
    unittest.main()
