from contextlib import closing
import fcntl
import json
from http.server import BaseHTTPRequestHandler, HTTPServer
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from threading import Event, Thread
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "lib"))
from netalertx_control import APIError, ChangeConflict, NetAlertXControl, Outcome, RESPONSE_LIMIT
from netalert_inventory import sync_names
from netalertx_operations import ArchiveBackups, Intent, InventoryOperations, PREVIEW_SECONDS, RETENTION_SECONDS, Refused


MAC = "02:00:00:00:00:01"
PATH = f"/device/{MAC}"


class NetAlertXControlTests(unittest.TestCase):
    def setUp(self):
        self.device = {
            "devMac": MAC, "devGUID": "a05ea18a-3af7-4a40-901d-b159e7231733", "devName": "Fixture",
            "devNameSource": "PG_MODEM", "devIsArchived": 0, "devEvents": 9, "devComments": "unchanged",
        }
        self.posts = []
        self.behavior = "normal"
        self.invalid_read = None
        self.source_db = None
        self.before_post = lambda: None
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                return

            def reply(self, code, content):
                body = content if isinstance(content, bytes) else json.dumps(content).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.headers.get("Authorization") != "Bearer fixture-only":
                    return self.reply(403, {})
                if self.path != PATH or fixture.device is None:
                    return self.reply(404, {})
                if fixture.invalid_read is not None:
                    return self.reply(200, fixture.invalid_read)
                return self.reply(200, fixture.device)

            def do_POST(self):
                if self.headers.get("Authorization") != "Bearer fixture-only":
                    return self.reply(403, {})
                data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fixture.before_post()
                fixture.posts.append((self.path, data))
                if fixture.behavior == "reject":
                    return self.reply(200, {"success": False})
                if fixture.behavior != "no_effect":
                    if self.path == PATH + "/set-alias":
                        fixture.device["devName"] = data["alias"]
                    elif self.path == PATH + "/update-column" and data["columnName"] == "devIsArchived":
                        fixture.device["devIsArchived"] = data["columnValue"]
                    else:
                        return self.reply(404, {})
                    if fixture.source_db is not None:
                        with closing(sqlite3.connect(fixture.source_db)) as db, db:
                            db.execute("UPDATE Devices SET devName=?, devIsArchived=? WHERE devMac=?",
                                       (fixture.device["devName"], fixture.device["devIsArchived"], MAC))
                if fixture.behavior == "lost_ack":
                    self.close_connection = True
                    return
                if fixture.behavior == "lost_read":
                    fixture.invalid_read = b"invalid"
                if fixture.behavior == "device_replaced":
                    fixture.device["devGUID"] = "502a30e6-e2e6-4e79-a088-e7ce04e997c4"
                if fixture.behavior == "source_changed":
                    fixture.device["devNameSource"] = "USER"
                return self.reply(200, {"success": True})

        server = HTTPServer(("127.0.0.1", 0), Handler)
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join, 3)
        self.addCleanup(server.shutdown)
        self.client = NetAlertXControl("fixture-only", port=server.server_port)
        self.port = server.server_port

    def test_three_changes_use_only_the_two_specific_endpoints(self):
        original = self.device.copy()
        device = self.client.read(MAC.replace(":", "-"))
        self.assertEqual(self.client.rename(device, " Çalışma Odası "), Outcome.VERIFIED)
        with self.assertRaises(ChangeConflict):
            self.client.rename(device, " Çalışma Odası ")
        self.assertEqual(self.client.set_archived(self.client.read(MAC), True), Outcome.VERIFIED)
        self.assertEqual(self.client.set_archived(self.client.read(MAC), False), Outcome.VERIFIED)
        self.assertEqual(self.posts, [
            (PATH + "/set-alias", {"alias": "Çalışma Odası"}),
            (PATH + "/update-column", {"columnName": "devIsArchived", "columnValue": 1}),
            (PATH + "/update-column", {"columnName": "devIsArchived", "columnValue": 0}),
        ])
        self.assertEqual(self.device, {**original, "devName": "Çalışma Odası"})

    def test_stale_or_invalid_preview_never_posts(self):
        snapshot = self.client.read(MAC)
        for column, value in (("devName", "Different"), ("devNameSource", "USER"), ("devIsArchived", 1),
                              ("devGUID", "502a30e6-e2e6-4e79-a088-e7ce04e997c4")):
            with self.subTest(column=column):
                old = self.device[column]
                self.device[column] = value
                with self.assertRaises(ChangeConflict):
                    self.client.rename(snapshot, "New alias")
                self.device[column] = old
        for alias in ("<script>", "Fixture", "Unknown", "bad\nalias", "x" * 129):
            with self.assertRaises(ValueError):
                self.client.rename(snapshot, alias)
        for mac in ("", "new", "internet", "00:00:00:00:00:00", "01:00:00:00:00:01", MAC + "/other"):
            with self.assertRaises(ValueError):
                self.client.read(mac)
        self.device = None
        with self.assertRaises(ChangeConflict):
            self.client.set_archived(snapshot, True)
        self.assertEqual(self.posts, [])

    def test_write_acknowledgement_is_not_the_readback(self):
        original = self.device.copy()
        for behavior, outcome in (
            ("reject", Outcome.REJECTED), ("no_effect", Outcome.MISMATCH), ("lost_ack", Outcome.OBSERVED),
            ("lost_read", Outcome.UNKNOWN), ("device_replaced", Outcome.UNKNOWN), ("source_changed", Outcome.MISMATCH),
        ):
            with self.subTest(behavior=behavior):
                self.behavior = behavior
                self.device = original.copy()
                self.posts.clear()
                self.invalid_read = None
                self.assertEqual(self.client.rename(self.client.read(MAC), "New alias"), outcome)
                self.assertEqual(len(self.posts), 1, "An ambiguous write must not automatically retry")

    def test_untrusted_reads_are_rejected_before_a_write(self):
        with self.assertRaisesRegex(APIError, "^forbidden$"):
            NetAlertXControl("not-authorized", port=self.port).read(MAC)
        snapshot = self.client.read(MAC)
        for body in (
            b'{"devMac":"a","devMac":"b"}', b"[" + b" " * RESPONSE_LIMIT,
            {**self.device, "devMac": "02:00:00:00:00:02"},
            {**self.device, "devIsArchived": True}, {**self.device, "devGUID": None},
        ):
            self.invalid_read = body
            with self.assertRaises(APIError):
                self.client.rename(snapshot, "New alias")
        self.assertEqual(self.posts, [])

    def journal(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.state = Path(directory.name)
        self.source_db = self.state / "source.db"
        self.backups = self.state / "backups"
        self.backups.mkdir(mode=0o700)
        self.device["devNameSource"] = "USER"
        with closing(sqlite3.connect(self.source_db)) as db, db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE Devices (devMac TEXT, devGUID TEXT, devName TEXT, devNameSource TEXT,
                                      devIsArchived INTEGER, devSourcePlugin TEXT DEFAULT 'ARPSCAN');
                CREATE TABLE Events (name TEXT);
                INSERT INTO Events VALUES ('history');
            """)
            db.execute("INSERT INTO Devices (devMac, devGUID, devName, devNameSource, devIsArchived) VALUES (?, ?, ?, ?, ?)",
                       tuple(self.device[key] for key in ("devMac", "devGUID", "devName", "devNameSource", "devIsArchived")))
        self.now = 1000.0
        self.policy = {("writer", kind): "rev1" for kind in ("rename", "archive", "restore")}
        self.policy["other", "rename"] = "rev1"
        return self.reopen_journal()

    def reopen_journal(self):
        return InventoryOperations(self.state, self.client, lambda who, kind: self.policy.get((who, kind)),
                                   clock=lambda: self.now, archive_backups=ArchiveBackups(self.source_db, self.backups))

    def test_archive_requires_a_verified_matching_backup_before_post(self):
        ops = self.journal()
        intent = Intent("archive", MAC)
        unconfigured = InventoryOperations(self.state, self.client, lambda *_: "rev1", clock=lambda: self.now)
        with self.assertRaisesRegex(Refused, "^backup_unavailable$"):
            unconfigured.preview("writer", intent)

        missing_source = InventoryOperations(
            self.state, self.client, lambda *_: "rev1", clock=lambda: self.now,
            archive_backups=ArchiveBackups(self.state / "missing.db", self.backups),
        )
        failed = missing_source.preview("writer", intent)
        self.assertEqual(missing_source.confirm("writer", failed.id, intent, failed.proof), "backup_unavailable")
        self.assertEqual(self.posts, [])

        with closing(sqlite3.connect(self.source_db)) as source:
            source.execute("UPDATE Devices SET devGUID='different'")
            source.commit()
            mismatch = ops.preview("writer", intent)
            self.assertEqual(ops.confirm("writer", mismatch.id, intent, mismatch.proof), "backup_device_changed")
            self.assertEqual(list(self.backups.iterdir()), [])
            self.assertEqual(self.posts, [])

            source.execute("UPDATE Devices SET devGUID=?", (self.device["devGUID"],))
            source.execute("INSERT INTO Events VALUES ('committed in WAL')")
            source.commit()
            preview = ops.preview("writer", intent)
            self.assertEqual(list(self.backups.iterdir()), [])
            backup = self.backups / f"archive-{preview.id}.db"
            pre_write = []

            def read_backup_before_post():
                if backup.exists():
                    with closing(sqlite3.connect(f"{backup.as_uri()}?mode=ro", uri=True)) as db:
                        pre_write.append((db.execute("SELECT devIsArchived FROM Devices").fetchone(),
                                          db.execute("SELECT name FROM Events ORDER BY rowid").fetchall()))

            self.before_post = read_backup_before_post
            self.assertEqual(ops.confirm("writer", preview.id, intent, preview.proof), "verified")
        self.assertEqual(pre_write, [((0,), [("history",), ("committed in WAL",)])])
        self.assertEqual(backup.stat().st_mode & 0o777, 0o600)
        self.assertEqual(list(self.backups.iterdir()), [backup])
        self.assertEqual(len(self.posts), 1)

    def test_label_survives_modem_sync_without_bypassing_locked_or_automatic_source(self):
        ops = self.journal()
        intent = Intent("rename", MAC, "Fixture room")
        for source in ("PG_MODEM", "PG_ALIAS", "LOCKED", None):
            self.device["devNameSource"] = source
            with self.assertRaisesRegex(Refused, "^name_source_not_editable$"):
                ops.preview("writer", intent)
        self.assertEqual(self.posts, [])
        self.device["devNameSource"] = "USER"
        preview = ops.preview("writer", intent)
        self.assertEqual(ops.confirm("writer", preview.id, intent, preview.proof), "verified")
        with closing(sqlite3.connect(self.source_db)) as db, db:
            self.assertEqual(sync_names(db, {MAC: "Router label"}, {MAC: "Local alias"}), 0)
            self.assertEqual(db.execute("SELECT devName, devNameSource FROM Devices").fetchone(), ("Fixture room", "USER"))

    def test_archive_retention_limit_preserves_existing_files_and_refuses_device_write(self):
        ops = self.journal()
        intent = Intent("archive", MAC)
        first = ops.preview("writer", intent)
        self.assertEqual(ops.confirm("writer", first.id, intent, first.proof), "verified")
        original = self.backups / f"archive-{first.id}.db"
        original_contents = original.read_bytes()
        restore = Intent("restore", MAC)
        reset = ops.preview("writer", restore)
        self.assertEqual(ops.confirm("writer", reset.id, restore, reset.proof), "verified")
        self.posts.clear()

        interrupted = self.backups / f"archive-{'a' * 32}.partial"
        interrupted.write_bytes(b"interrupted archive copy")
        for cap in ({"MAX_ARCHIVE_BACKUPS": 2}, {"MAX_ARCHIVE_BYTES": 2 * len(original_contents)}):
            with self.subTest(cap=cap), patch.multiple("netalertx_operations", **cap):
                preview = ops.preview("writer", intent)
                self.assertEqual(ops.confirm("writer", preview.id, intent, preview.proof), "backup_limit")
                self.assertEqual(ops.status("writer", preview.id), "backup_limit")
        self.assertEqual(set(self.backups.iterdir()), {original, interrupted})
        self.assertEqual(original.read_bytes(), original_contents)
        self.assertEqual(interrupted.read_bytes(), b"interrupted archive copy")
        self.assertEqual(self.posts, [])

    def test_archive_refuses_when_volume_capacity_drops_before_publication(self):
        ops = self.journal()
        intent = Intent("archive", MAC)
        low = SimpleNamespace(f_bavail=1, f_frsize=4096)
        enough = SimpleNamespace(f_bavail=1024 * 1024, f_frsize=4096)
        for readings in ([low], [enough, low]):
            with self.subTest(readings=readings), patch("netalertx_operations.os.fstatvfs", side_effect=readings):
                preview = ops.preview("writer", intent)
                self.assertEqual(ops.confirm("writer", preview.id, intent, preview.proof), "backup_low_space")
            self.assertEqual(list(self.backups.iterdir()), [])
            self.assertEqual(self.posts, [])
        self.assertFalse(self.client.read(MAC).archived)

    def test_archive_does_not_write_while_another_journal_owns_the_backup_directory(self):
        ops = self.journal()
        intent = Intent("archive", MAC)
        preview = ops.preview("writer", intent)
        fd = os.open(self.backups, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            self.assertEqual(ops.confirm("writer", preview.id, intent, preview.proof), "backup_busy")
        finally:
            os.close(fd)
        self.assertEqual(self.posts, [])
        self.assertEqual(list(self.backups.iterdir()), [])

    def test_journal_binds_intent_actor_and_policy_and_does_not_store_device_data(self):
        ops = self.journal()
        intent = Intent("rename", MAC, "Fixture room")
        preview = ops.preview("writer", intent)
        self.assertEqual(preview.before.name, "Fixture")
        self.assertEqual(preview.after.name, "Fixture room")
        self.assertNotIn(preview.proof, repr(preview))
        with self.assertRaisesRegex(Refused, "^unknown_operation$"):
            ops.confirm("other", preview.id, intent, preview.proof)
        with self.assertRaisesRegex(Refused, "^not_authorized$"):
            ops.preview("other", Intent("archive", MAC))
        for changed in (Intent("rename", MAC, "Different"), Intent("archive", MAC),
                        Intent("rename", "02:00:00:00:00:02", "Fixture room")):
            with self.assertRaisesRegex(Refused, "^confirmation_mismatch$"):
                ops.confirm("writer", preview.id, changed, preview.proof)
        self.policy["writer", "rename"] = "rev2"
        with self.assertRaisesRegex(Refused, "^stale_preview$"):
            ops.confirm("writer", preview.id, intent, preview.proof)
        self.assertEqual(self.posts, [])
        payload = (self.state / "inventory-operations.db").read_bytes()
        for value in (MAC, self.device["devGUID"], "Fixture", "Fixture room", "fixture-only", preview.proof):
            self.assertNotIn(value.encode(), payload)

    def test_journal_cancel_expiry_and_changed_device_do_not_post(self):
        ops = self.journal()
        intent = Intent("archive", MAC)
        cancelled = ops.preview("writer", intent)
        self.assertEqual(ops.cancel("writer", cancelled.id), "cancelled")
        self.assertEqual(ops.confirm("writer", cancelled.id, intent, cancelled.proof), "cancelled")
        expired = ops.preview("writer", intent)
        self.now += PREVIEW_SECONDS
        self.assertEqual(ops.status("writer", expired.id), "expired")
        with self.assertRaisesRegex(Refused, "^stale_preview$"):
            ops.confirm("writer", expired.id, intent, expired.proof)
        changed = ops.preview("writer", intent)
        self.device["devNameSource"] = "LOCKED"
        with self.assertRaisesRegex(Refused, "^device_changed$"):
            ops.confirm("writer", changed.id, intent, changed.proof)
        self.assertEqual(self.posts, [])

    def test_revoked_while_fetching_final_snapshot_never_reaches_post(self):
        ops = self.journal()
        intent = Intent("archive", MAC)
        preview = ops.preview("writer", intent)
        read = self.client.read
        checks = []

        def revoke_after_read(mac):
            result = read(mac)
            checks.append(mac)
            if len(checks) == 2:
                del self.policy["writer", "archive"]
            return result

        with patch.object(self.client, "read", side_effect=revoke_after_read):
            self.assertEqual(ops.confirm("writer", preview.id, intent, preview.proof), "stale_preview")
        self.assertEqual(self.posts, [])

    def test_concurrent_confirm_and_reopened_journal_do_not_replay(self):
        ops = self.journal()
        intent, undo = Intent("archive", MAC), Intent("restore", MAC)
        first, second = ops.preview("writer", intent), ops.preview("writer", intent)
        started, proceed = Event(), Event()
        output = []
        apply = self.client.set_archived

        def pause(*args, **kwargs):
            started.set()
            if not proceed.wait(5):
                raise TimeoutError("test operation not released")
            return apply(*args, **kwargs)

        with patch.object(self.client, "set_archived", side_effect=pause):
            thread = Thread(target=lambda: output.append(ops.confirm("writer", first.id, intent, first.proof)))
            thread.start()
            try:
                self.assertTrue(started.wait(5))
                other = self.reopen_journal()
                self.assertEqual(other.status("writer", first.id), "running")
                self.assertEqual(other.status("writer", second.id), "superseded")
                with self.assertRaisesRegex(Refused, "^busy$"):
                    other.confirm("writer", first.id, intent, first.proof)
                with self.assertRaisesRegex(Refused, "^busy$"):
                    other.reconcile("writer", first.id, intent, first.proof)
            finally:
                proceed.set()
                thread.join(5)
        self.assertEqual(output, ["verified"])
        other = self.reopen_journal()
        self.assertEqual(other.confirm("writer", first.id, intent, first.proof), "verified")
        restore = other.preview("writer", undo)
        self.assertEqual(other.confirm("writer", restore.id, undo, restore.proof), "verified")
        self.assertEqual(other.confirm("writer", second.id, intent, second.proof), "superseded")
        self.assertEqual([payload["columnValue"] for _, payload in self.posts], [1, 0])

    def test_process_exit_after_post_keeps_unknown_and_blocks_new_writes(self):
        ops = self.journal()
        intent = Intent("rename", MAC, "Fixture room")
        preview = ops.preview("writer", intent)
        child = """
import json
import os
from pathlib import Path
import sys
sys.path.insert(0, sys.argv[1])
from netalertx_control import NetAlertXControl
from netalertx_operations import Intent, InventoryOperations

state, port, now, operation, proof, mac, alias = json.load(sys.stdin)
class InterruptedClient(NetAlertXControl):
    def rename(self, *args, **kwargs):
        super().rename(*args, **kwargs)
        os._exit(42)

ops = InventoryOperations(Path(state), InterruptedClient("fixture-only", port),
                          lambda principal, kind: "rev1" if (principal, kind) == ("writer", "rename") else None,
                          clock=lambda: now)
ops.confirm("writer", operation, Intent("rename", mac, alias), proof)
"""
        result = subprocess.run(
            [sys.executable, "-B", "-c", child, str(Path(__file__).resolve().parents[1] / "scripts" / "lib")],
            input=json.dumps([str(self.state), self.port, self.now, preview.id, preview.proof, intent.mac, intent.alias]),
            text=True, capture_output=True, timeout=10,
        )
        self.assertEqual(result.returncode, 42, result.stderr)
        self.assertEqual(len(self.posts), 1)
        other = self.reopen_journal()
        self.assertEqual(other.status("writer", preview.id), "unknown")
        self.assertEqual(other.confirm("writer", preview.id, intent, preview.proof), "unknown")
        self.now += 2 * RETENTION_SECONDS
        current = Intent("archive", MAC)
        next_preview = other.preview("writer", current)
        with self.assertRaisesRegex(Refused, "^reconciliation_required$"):
            other.confirm("writer", next_preview.id, current, next_preview.proof)
        self.assertEqual(len(self.posts), 1)

        with self.assertRaisesRegex(Refused, "^unknown_operation$"):
            other.reconcile("other", preview.id, intent, preview.proof)
        with self.assertRaisesRegex(Refused, "^confirmation_mismatch$"):
            other.reconcile("writer", preview.id, intent, "0" * 64)
        with self.assertRaisesRegex(Refused, "^operation_not_uncertain$"):
            other.reconcile("writer", next_preview.id, current, next_preview.proof)

        applied = self.device.copy()
        for column, value in (("devName", "Fixture"), ("devNameSource", "LOCKED"), ("devIsArchived", 1),
                              ("devGUID", "502a30e6-e2e6-4e79-a088-e7ce04e997c4")):
            with self.subTest(column=column):
                self.device = {**applied, column: value}
                self.assertEqual(other.reconcile("writer", preview.id, intent, preview.proof), "unknown")
        self.device = applied
        self.invalid_read = b"unavailable"
        self.assertEqual(other.reconcile("writer", preview.id, intent, preview.proof), "unknown")
        self.invalid_read = None

        client_read = self.client.read

        def revoke_while_reading(mac):
            device = client_read(mac)
            del self.policy["writer", "rename"]
            return device

        with patch.object(self.client, "read", side_effect=revoke_while_reading):
            with self.assertRaisesRegex(Refused, "^not_authorized$"):
                other.reconcile("writer", preview.id, intent, preview.proof)
        self.policy["writer", "rename"] = "rev1"
        self.assertEqual(other.status("writer", preview.id), "unknown")
        self.assertEqual(other.reconcile("writer", preview.id, intent, preview.proof), Outcome.OBSERVED.value)
        other = self.reopen_journal()
        self.assertEqual(other.status("writer", preview.id), Outcome.OBSERVED.value)
        self.assertEqual(other.reconcile("writer", preview.id, intent, preview.proof), Outcome.OBSERVED.value)
        self.assertEqual(other.confirm("writer", preview.id, intent, preview.proof), Outcome.OBSERVED.value)
        self.assertEqual(len(self.posts), 1, "Reconciliation must never make a POST")
        self.assertEqual(other.confirm("writer", next_preview.id, current, next_preview.proof), "verified")
        self.assertEqual(len(self.posts), 2)
