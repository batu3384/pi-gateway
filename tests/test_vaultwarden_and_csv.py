#!/usr/bin/env python3
"""Contract and unit tests for Vaultwarden integration and offline CSV password merger."""

from __future__ import annotations

import csv
import importlib.util
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_merger():
    spec = importlib.util.spec_from_file_location("merge_passwords_csv", ROOT / "scripts/mac/merge-passwords-csv.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


class TestVaultwardenContracts(unittest.TestCase):
    def test_compose_security_and_pinning(self):
        compose = (ROOT / "compose/docker-compose.yml").read_text(encoding="utf-8")
        self.assertIn("vaultwarden:", compose)
        self.assertIn("vaultwarden/server:1.37.5@sha256:", compose)
        self.assertIn('127.0.0.1:${VAULTWARDEN_PORT:-8222}:80', compose)
        self.assertIn('SIGNUPS_ALLOWED: "${VAULTWARDEN_SIGNUPS_ALLOWED:-false}"', compose)
        self.assertIn('profiles: ["vaultwarden"]', compose)
        self.assertIn("../data/vaultwarden:/data", compose)

    def test_openbot_sandbox_blocks_vaultwarden_data(self):
        sandbox = (ROOT / "host/systemd/openbot.service.d/50-pi-gateway-sandbox.conf").read_text(encoding="utf-8")
        self.assertIn("-/mnt/ssd/pi-gateway-data", sandbox)
        self.assertIn("IPAddressDeny=172.16.0.0/12", sandbox)

    def test_recovery_sqlite_stages_and_verifies_vaultwarden_db(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            db_path = root / "data/vaultwarden/db.sqlite3"
            db_path.parent.mkdir(parents=True)
            con = sqlite3.connect(db_path)
            con.execute("PRAGMA journal_mode=WAL")
            con.execute("CREATE TABLE users (uuid TEXT PRIMARY KEY)")
            con.execute("CREATE TABLE ciphers (uuid TEXT PRIMARY KEY)")
            con.execute("INSERT INTO users VALUES ('u1')")
            con.commit()
            con.close()

            stage = root / "stage"
            helper = [sys.executable, str(ROOT / "scripts/lib/recovery-sqlite.py")]
            subprocess.run(
                helper + ["stage", str(root), "--stage", str(stage), "--require", "data/vaultwarden/db.sqlite3"],
                check=True,
                capture_output=True,
            )
            subprocess.run(
                helper + ["verify", str(stage), "--require", "data/vaultwarden/db.sqlite3"],
                check=True,
                capture_output=True,
            )

    def test_recovery_sqlite_stages_and_verifies_grafana_and_devin_dbs(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            native = root / "native"
            graf = root / "data/grafana/grafana.db"
            graf.parent.mkdir(parents=True)
            con = sqlite3.connect(graf)
            con.execute("CREATE TABLE user (id INTEGER PRIMARY KEY)")
            con.execute("CREATE TABLE dashboard (id INTEGER PRIMARY KEY)")
            con.commit()
            con.close()

            devin = native / "devin-cli/sessions.db"
            devin.parent.mkdir(parents=True)
            con = sqlite3.connect(devin)
            con.execute("PRAGMA journal_mode=WAL")
            con.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY)")
            con.execute("INSERT INTO sessions VALUES ('s1')")
            con.commit()
            con.close()

            stage = root / "stage"
            helper = [sys.executable, str(ROOT / "scripts/lib/recovery-sqlite.py")]
            subprocess.run(
                helper
                + [
                    "stage", str(root), "--stage", str(stage), "--native", str(native),
                    "--require", "data/grafana/grafana.db",
                    "--require", "openbot-devin/sessions.db",
                ],
                check=True,
                capture_output=True,
            )
            (stage / "recovery").mkdir(exist_ok=True)
            (stage / "sqlite-manifest.txt").replace(stage / "recovery/sqlite-manifest.txt")
            subprocess.run(
                helper
                + [
                    "verify", str(stage),
                    "--require", "data/grafana/grafana.db",
                    "--require", "openbot-devin/sessions.db",
                ],
                check=True,
                capture_output=True,
            )

    def test_recovery_sqlite_exclude_only_and_append_manifest(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vw = root / "data/vaultwarden/db.sqlite3"
            vw.parent.mkdir(parents=True)
            con = sqlite3.connect(vw)
            con.execute("CREATE TABLE users (uuid TEXT PRIMARY KEY)")
            con.execute("CREATE TABLE ciphers (uuid TEXT PRIMARY KEY)")
            con.commit()
            con.close()

            graf = root / "data/grafana/grafana.db"
            graf.parent.mkdir(parents=True)
            con = sqlite3.connect(graf)
            con.execute("CREATE TABLE user (id INTEGER PRIMARY KEY)")
            con.execute("CREATE TABLE dashboard (id INTEGER PRIMARY KEY)")
            con.commit()
            con.close()

            stage = root / "stage"
            helper = [sys.executable, str(ROOT / "scripts/lib/recovery-sqlite.py")]
            subprocess.run(
                helper
                + [
                    "stage", str(root), "--stage", str(stage),
                    "--exclude", "data/grafana/grafana.db",
                    "--require", "data/vaultwarden/db.sqlite3",
                ],
                check=True,
                capture_output=True,
            )
            manifest = (stage / "sqlite-manifest.txt").read_text(encoding="utf-8").splitlines()
            self.assertEqual(manifest, ["data/vaultwarden/db.sqlite3"])

            subprocess.run(
                helper
                + [
                    "stage", str(root), "--stage", str(stage),
                    "--only", "data/grafana/grafana.db",
                    "--require", "data/grafana/grafana.db",
                    "--append-manifest",
                ],
                check=True,
                capture_output=True,
            )
            manifest = (stage / "sqlite-manifest.txt").read_text(encoding="utf-8").splitlines()
            self.assertEqual(manifest, ["data/vaultwarden/db.sqlite3", "data/grafana/grafana.db"])


class TestPasswordCsvMerger(unittest.TestCase):
    def test_merge_dedup_conflict_and_permissions(self):
        mod = load_merger()
        self.assertTrue(callable(mod.main))
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            chrome = tmp / "chrome.csv"
            apple = tmp / "apple.csv"
            out = tmp / "bitwarden.csv"

            chrome.write_text(
                "name,url,username,password,note\n"
                "GitHub,https://www.github.com/login,user@example.com,SecRet1!,chrome note\n"
                "Bank,https://bank.example.com,alice,OldPass1,\n"
                "OnlyChrome,https://chrome-only.test,bob,BobPass,\n",
                encoding="utf-8",
            )
            apple.write_text(
                "Title,URL,Username,Password,Notes,OTPAuth\n"
                "GitHub,https://github.com,user@example.com,SecRet1!,apple note,otpauth://totp/GH?secret=AAA\n"
                "Bank,https://www.bank.example.com,alice,NewPass2,updated,\n",
                encoding="utf-8",
            )

            proc = subprocess.run(
                [sys.executable, str(ROOT / "scripts/mac/merge-passwords-csv.py"),
                 "--chrome", str(chrome), "--apple", str(apple), "--out", str(out)],
                check=True,
                capture_output=True,
                text=True,
            )
            # Never leak secrets to stdout/stderr
            for secret in ("SecRet1!", "OldPass1", "NewPass2", "BobPass", "secret=AAA"):
                self.assertNotIn(secret, proc.stdout)
                self.assertNotIn(secret, proc.stderr)
            self.assertIn("exact_duplicates_removed=1", proc.stdout)
            self.assertIn("password_conflicts_kept=2", proc.stdout)

            # Output permissions must be 0600
            self.assertEqual(stat.S_IMODE(out.stat().st_mode), 0o600)

            with out.open("r", encoding="utf-8", newline="") as fh:
                rows = list(csv.DictReader(fh))
            self.assertEqual(len(rows), 4)
            gh = [r for r in rows if r["name"] == "GitHub"][0]
            self.assertEqual(gh["login_totp"], "otpauth://totp/GH?secret=AAA")
            self.assertIn("chrome note", gh["notes"])
            self.assertIn("apple note", gh["notes"])
            banks = [r for r in rows if r["name"] == "Bank"]
            self.assertEqual({b["login_password"] for b in banks}, {"OldPass1", "NewPass2"})
            self.assertTrue(all(b["folder"] == "Cakisan-Kontrol-Et" for b in banks))


if __name__ == "__main__":
    unittest.main()
