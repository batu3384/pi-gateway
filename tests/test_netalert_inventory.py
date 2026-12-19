"""Exercise name reconciliation and reversible archival on a WAL database."""
from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

LIB = Path(__file__).resolve().parents[1] / "scripts" / "lib"
sys.path.insert(0, str(LIB))

import netalert_inventory as inventory  # noqa: E402


class NetAlertInventoryTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.database = root / "app.db"
        self.snapshot = root / "inventory.json"
        self.aliases = root / "aliases.json"
        self.now = datetime.now(timezone.utc)
        self.con = sqlite3.connect(self.database)
        self.addCleanup(self.con.close)
        self.con.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE Devices (
              devMac TEXT PRIMARY KEY, devName TEXT DEFAULT '(unknown)',
              devNameSource TEXT DEFAULT 'NEWDEV', devSourcePlugin TEXT DEFAULT 'ARPSCAN',
              devPresentLastScan INTEGER DEFAULT 0, devIsArchived INTEGER DEFAULT 0,
              devLastConnection TEXT, devFavorite INTEGER DEFAULT 0, devAlertDown INTEGER DEFAULT 0,
              devStaticIP INTEGER DEFAULT 0, devScan INTEGER DEFAULT 1, devOwner TEXT,
              devComments TEXT, devType TEXT, devGroup TEXT, devLocation TEXT
            );
            CREATE TABLE Settings (setKey TEXT, setValue TEXT);
            INSERT INTO Settings VALUES ('TIMEZONE', 'UTC');
            CREATE TABLE Events (event TEXT);
            INSERT INTO Events VALUES ('history stays');
        """)

    def add_device(self, mac, **fields):
        fields.setdefault("devLastConnection", (self.now - timedelta(days=31)).isoformat())
        fields["devMac"] = mac
        cols = ", ".join(fields)
        params = ", ".join("?" for _ in fields)
        self.con.execute(f"INSERT INTO Devices ({cols}) VALUES ({params})", tuple(fields.values()))
        self.con.commit()

    def set_snapshot(self, *devices, minutes_ago=0):
        self.snapshot.write_text(json.dumps({
            "schema_version": 1,
            "fetched_at": (self.now - timedelta(minutes=minutes_ago)).isoformat(),
            "devices": devices,
        }))

    def cli(self, action, *args, check=True):
        return subprocess.run(
            [sys.executable, str(LIB / "netalert_inventory.py"), action, "--db", str(self.database),
             "--snapshot", str(self.snapshot), "--aliases", str(self.aliases), *map(str, args)],
            text=True, capture_output=True, check=check,
        )

    def test_sync_only_exact_mac_and_preserves_manual_names(self):
        first, second, manual, ambiguous, unnamed = (f"02:00:00:00:00:{i:02x}" for i in range(5))
        for mac in (first, second, ambiguous, unnamed):
            self.add_device(mac)
        self.add_device(manual, devName="Manual label", devNameSource="USER")
        self.add_device("00:11:22:33:44:55", devSourcePlugin="local_MAC")
        self.aliases.write_text(json.dumps({second: "Desk", "192.0.2.3": "Not a MAC"}))
        devices = [
            {"mac": first.upper(), "name": "Actual phone"},
            {"mac": second, "name": "Advertised host"},
            {"mac": manual, "name": "Do not replace"},
            {"mac": ambiguous, "name": "First"},
            {"mac": ambiguous, "name": "Second"},
            {"mac": unnamed, "name": unnamed, "ip": "192.0.2.3"},
        ]
        self.set_snapshot(*devices)
        self.assertIn("names updated: 3", self.cli("sync").stdout)
        self.assertEqual(self.cli("sync").stdout, "")
        rows = {mac: (name, source) for mac, name, source in self.con.execute(
            "SELECT devMac, devName, devNameSource FROM Devices"
        )}
        self.assertEqual(rows[first], ("Actual phone", "PG_MODEM"))
        self.assertEqual(rows[second], ("Desk", "PG_ALIAS"))
        self.assertEqual(rows[manual], ("Manual label", "USER"))
        self.assertEqual(rows[ambiguous], ("(unknown)", "NEWDEV"))
        self.assertEqual(rows[unnamed], ("(unknown)", "NEWDEV"))
        self.assertEqual(rows["00:11:22:33:44:55"], ("Pi Gateway", "PG_LOCAL"))
        devices[0]["name"] = "New name"
        self.set_snapshot(*devices, minutes_ago=60)
        self.assertIn("skipped", self.cli("sync").stdout)
        self.assertEqual(self.cli("archive", check=False).returncode, 1)
        self.assertEqual(self.con.execute("SELECT devName FROM Devices WHERE devMac=?", (first,)).fetchone(),
                         ("Actual phone",))

    def test_archive_previews_and_keeps_history_with_verified_backup(self):
        target = "02:00:00:00:00:01"
        known = "02:00:00:00:00:02"
        self.add_device(target)
        self.add_device(known)
        self.add_device("02:00:00:00:00:03", devPresentLastScan=1)
        self.add_device("02:00:00:00:00:04", devFavorite=1)
        self.add_device("02:00:00:00:00:05", devName="Printer")
        self.add_device("02:00:00:00:00:06", devLastConnection="not a timestamp")
        self.add_device("02:00:00:00:00:07", devLastConnection=self.now.isoformat())
        self.add_device("02:00:00:00:00:08", devNameSource="LOCKED")
        self.add_device("00:00:00:00:00:09")
        self.set_snapshot({"mac": known})
        self.assertIn("archive candidates: 1", self.cli("archive").stdout)
        self.assertEqual(self.cli("archive", "--apply", check=False).returncode, 2)
        self.assertEqual(self.con.execute("SELECT SUM(devIsArchived) FROM Devices").fetchone(), (0,))
        path = self.database.with_name("backup.db")
        self.assertIn("archived: 1", self.cli("archive", "--apply", "--backup", path).stdout)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        with closing(inventory.open_db(path, "ro")) as backup:
            self.assertEqual(backup.execute("SELECT SUM(devIsArchived) FROM Devices").fetchone(), (0,))
        self.assertEqual(self.con.execute("SELECT devMac FROM Devices WHERE devIsArchived=1").fetchall(),
                         [(target,)])
        self.assertEqual(self.con.execute("SELECT event FROM Events").fetchall(), [("history stays",)])

    def test_rejects_addresses_placeholders_and_markup_as_names(self):
        for value in ("2001:db8::1", "10.0.0.9", "0200.0000.0001", "<img>", "invisible\u202e", "(unknown)"):
            self.assertEqual(inventory.clean_name(value), "")
        self.assertEqual(inventory.clean_name("Cihaz Adı - 1"), "Cihaz Adı - 1")
