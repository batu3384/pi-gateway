"""Durable approvals for the local inventory adapter; no listening endpoint."""

from contextlib import closing, contextmanager
from dataclasses import dataclass, field, replace
import fcntl
import hmac
import json
import math
import os
from pathlib import Path
import re
import secrets
import sqlite3
import stat
import time

from netalert_inventory import backup_db, clean_name, open_db, unicast_mac
from netalertx_control import APIError, ChangeConflict, Device, NetAlertXControl, Outcome


PREVIEW_SECONDS = 45
RETENTION_SECONDS = 86_400
MAX_OPERATIONS = 512
OPERATION_ID = re.compile(r"[0-9a-f]{32}")
PROOF = re.compile(r"[0-9a-f]{64}")
ARCHIVE_BACKUP_SECONDS = 10
MAX_ARCHIVE_BACKUPS = 16
MAX_ARCHIVE_BYTES = 256 * 1024**2
MIN_ARCHIVE_FREE_BYTES = 512 * 1024**2
ARCHIVE_FILE = re.compile(r"archive-([0-9a-f]{32})\.(?:db|partial)(?:-journal|-wal|-shm)?")


class Refused(RuntimeError):
    """No new device write was issued."""


@dataclass(frozen=True)
class Intent:
    kind: str
    mac: str
    alias: str | None = None

    def __post_init__(self):
        mac = unicast_mac(self.mac)
        if not mac or self.kind not in ("rename", "archive", "restore"):
            raise ValueError("invalid inventory target or action")
        alias = clean_name(self.alias) if self.kind == "rename" else None
        if (self.kind == "rename" and not alias) or (self.kind != "rename" and self.alias is not None):
            raise ValueError("invalid alias")
        object.__setattr__(self, "mac", mac)
        object.__setattr__(self, "alias", alias)

    def expected(self, before: Device) -> Device:
        if self.kind == "rename":
            return replace(before, name=self.alias)
        return replace(before, archived=self.kind == "archive")


@dataclass(frozen=True)
class Preview:
    id: str
    proof: str = field(repr=False)
    expires: float
    before: Device = field(repr=False)
    after: Device = field(repr=False)


def _seal(proof: str, *values) -> bytes:
    return hmac.digest(bytes.fromhex(proof), json.dumps(values, ensure_ascii=True).encode(), "sha256")


def _snapshot_seal(proof: str, device: Device) -> bytes:
    return _seal(proof, device.mac, str(device.guid), device.name, device.name_source, device.archived)


def _require_private_directory(directory: Path) -> None:
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError("private directory required")
    permissions = directory.stat()
    if permissions.st_uid != os.geteuid() or permissions.st_mode & 0o077:
        raise ValueError("private directory required")


@dataclass(frozen=True)
class ArchiveBackups:
    source: Path
    directory: Path

    def create(self, operation: str, before: Device) -> None:
        _require_private_directory(self.directory)
        if not OPERATION_ID.fullmatch(operation):
            raise ValueError("invalid operation ID")
        fd = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise Refused("backup_busy") from error
            self._create_locked(fd, operation, before)
        finally:
            os.close(fd)

    def _create_locked(self, fd: int, operation: str, before: Device) -> None:
        def verify(db):
            rows = db.execute("""
                SELECT LOWER(devGUID), devName, devNameSource, devIsArchived
                FROM Devices WHERE LOWER(devMac)=? LIMIT 2
            """, (before.mac,)).fetchall()
            if rows != [(str(before.guid), before.name, before.name_source, 0)]:
                raise Refused("backup_device_changed")

        destination = self.directory / f"archive-{operation}.db"
        staged = destination.with_suffix(".partial")
        with closing(open_db(self.source, "ro")) as source:
            # Size and copy the same SQLite snapshot, including committed WAL pages.
            source.execute("BEGIN")
            pages = source.execute("PRAGMA page_count").fetchone()[0]
            page_size = source.execute("PRAGMA page_size").fetchone()[0]
            size = pages * page_size
            self._check_budget(fd, size)
            backup_db(source, staged, verify=verify, timeout=ARCHIVE_BACKUP_SECONDS)
        try:
            if staged.stat().st_size != size:
                raise Refused("backup_size_changed")
            self._require_free(fd, MIN_ARCHIVE_FREE_BYTES)
            with staged.open("rb") as copy:
                os.fsync(copy.fileno())
            os.link(staged, destination)
        finally:
            staged.unlink()
        os.fsync(fd)

    def _check_budget(self, fd: int, new_size: int) -> None:
        operations = set()
        total = new_size
        if total > MAX_ARCHIVE_BYTES:
            raise Refused("backup_limit")
        with os.scandir(fd) as entries:
            for entry in entries:
                match = ARCHIVE_FILE.fullmatch(entry.name)
                info = entry.stat(follow_symlinks=False)
                if match is None or not stat.S_ISREG(info.st_mode):
                    raise Refused("backup_directory_unexpected")
                operations.add(match[1])
                total += info.st_size
                if len(operations) >= MAX_ARCHIVE_BACKUPS or total > MAX_ARCHIVE_BYTES:
                    raise Refused("backup_limit")
        # SQLite may need space for both the copy and its temporary journal files.
        self._require_free(fd, MIN_ARCHIVE_FREE_BYTES + 3 * new_size)

    @staticmethod
    def _require_free(fd: int, minimum: int) -> None:
        volume = os.fstatvfs(fd)
        if volume.f_bavail * volume.f_frsize < minimum:
            raise Refused("backup_low_space")


class InventoryOperations:
    """The state directory belongs to this process owner and one NetAlertX installation."""

    def __init__(self, directory: Path, client: NetAlertXControl, authorization, clock=time.time, *,
                 archive_backups: ArchiveBackups | None = None):
        _require_private_directory(directory)
        self.directory = directory
        self.client = client
        self.authorization = authorization
        self.clock = clock
        self.archive_backups = archive_backups

    def _database(self):
        db = sqlite3.connect(self.directory / "inventory-operations.db", timeout=2)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA synchronous=FULL")
            db.execute("""
                CREATE TABLE IF NOT EXISTS inventory_operation (
                    id TEXT PRIMARY KEY, principal TEXT NOT NULL, kind TEXT NOT NULL,
                    policy TEXT NOT NULL, created REAL NOT NULL, status TEXT NOT NULL,
                    intent BLOB, snapshot BLOB
                )
            """)
        except sqlite3.Error:
            db.close()
            raise
        return db

    def _policy(self, principal, kind):
        policy = self.authorization(principal, kind)
        if not policy:
            raise Refused("not_authorized")
        return policy

    def _row(self, db, principal, operation):
        if not isinstance(operation, str) or not OPERATION_ID.fullmatch(operation):
            raise Refused("unknown_operation")
        row = db.execute("SELECT * FROM inventory_operation WHERE id=? AND principal=?",
                         (operation, principal)).fetchone()
        if row is None:
            raise Refused("unknown_operation")
        self._policy(principal, row["kind"])
        return row

    def _current(self, row):
        return row["created"] <= self.clock() < row["created"] + PREVIEW_SECONDS

    def _require_supported(self, intent: Intent, before: Device) -> None:
        # The alias endpoint preserves provenance; it cannot lock an automatic name or unlock a locked one.
        if intent.kind == "rename" and before.name_source != "USER":
            raise Refused("name_source_not_editable")
        if intent.kind == "archive" and self.archive_backups is None:
            raise Refused("backup_unavailable")

    @contextmanager
    def _lock(self):
        with (self.directory / "inventory.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise Refused("busy") from error
            yield

    def preview(self, principal: str, intent: Intent) -> Preview:
        policy = self._policy(principal, intent.kind)
        with self._lock():
            before = self.client.read(intent.mac)
            self._require_supported(intent, before)
            after = intent.expected(before)
            if before == after:
                raise Refused("unchanged")
            timestamp = self.clock()
            if not math.isfinite(timestamp) or self._policy(principal, intent.kind) != policy:
                raise Refused("stale_preview")
            operation, proof = secrets.token_hex(16), secrets.token_hex(32)
            with closing(self._database()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("DELETE FROM inventory_operation WHERE status NOT IN ('running', 'unknown') AND created < ?",
                           (timestamp - RETENTION_SECONDS,))
                if db.execute("SELECT COUNT(*) FROM inventory_operation").fetchone()[0] >= MAX_OPERATIONS:
                    raise Refused("operation_limit")
                db.execute("INSERT INTO inventory_operation VALUES (?, ?, ?, ?, ?, 'preview', ?, ?)", (
                    operation, principal, intent.kind, policy, timestamp,
                    _seal(proof, intent.kind, intent.mac, intent.alias), _snapshot_seal(proof, before),
                ))
        return Preview(operation, proof, timestamp + PREVIEW_SECONDS, before, after)

    def status(self, principal: str, operation: str) -> str:
        with closing(self._database()) as db, db:
            row = self._row(db, principal, operation)
        if row["status"] == "preview":
            return "preview" if self._current(row) else "expired"
        if row["status"] != "running":
            return row["status"]
        try:
            with self._lock(), closing(self._database()) as db, db:
                db.execute("UPDATE inventory_operation SET status='unknown' WHERE id=? AND status='running'",
                           (operation,))
                return self._row(db, principal, operation)["status"]
        except Refused as error:
            if str(error) != "busy":
                raise
            return "running"

    def cancel(self, principal: str, operation: str) -> str:
        with closing(self._database()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = self._row(db, principal, operation)
            if row["status"] != "preview":
                return row["status"]
            if not self._current(row):
                return "expired"
            db.execute("UPDATE inventory_operation SET status='cancelled', snapshot=NULL WHERE id=?", (operation,))
            return "cancelled"

    @staticmethod
    def _check_intent(row, intent: Intent, proof: str) -> None:
        if (not isinstance(proof, str) or not PROOF.fullmatch(proof)
                or not hmac.compare_digest(row["intent"], _seal(proof, intent.kind, intent.mac, intent.alias))):
            raise Refused("confirmation_mismatch")

    def reconcile(self, principal: str, operation: str, intent: Intent, proof: str) -> str:
        """Observe the expected final state without claiming who caused it."""
        with self._lock():
            with closing(self._database()) as db, db:
                row = self._row(db, principal, operation)
                self._check_intent(row, intent, proof)
                if row["status"] == Outcome.OBSERVED.value:
                    return row["status"]
                if row["status"] not in ("running", "unknown"):
                    raise Refused("operation_not_uncertain")
                policy = self._policy(principal, row["kind"])
                db.execute("UPDATE inventory_operation SET status='unknown' WHERE id=?", (operation,))
            if row["snapshot"] is None:
                return "unknown"
            try:
                observed = self.client.read(intent.mac)
            except APIError:
                return "unknown"
            if self._policy(principal, row["kind"]) != policy:
                raise Refused("policy_changed")
            if not hmac.compare_digest(row["snapshot"], _snapshot_seal(proof, observed)):
                return "unknown"
            result = Outcome.OBSERVED.value
            with closing(self._database()) as db, db:
                db.execute("UPDATE inventory_operation SET status=?, snapshot=NULL WHERE id=?", (result, operation))
            return result

    def confirm(self, principal: str, operation: str, intent: Intent, proof: str) -> str:
        with self._lock():
            with closing(self._database()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                row = self._row(db, principal, operation)
                self._check_intent(row, intent, proof)
                if row["status"] == "running":
                    db.execute("UPDATE inventory_operation SET status='unknown' WHERE id=?", (operation,))
                    return "unknown"
                if row["status"] != "preview":
                    return row["status"]
                if db.execute("SELECT 1 FROM inventory_operation WHERE status IN ('running', 'unknown')").fetchone():
                    raise Refused("reconciliation_required")
                if not self._current(row) or self._policy(principal, row["kind"]) != row["policy"]:
                    raise Refused("stale_preview")
                try:
                    before = self.client.read(intent.mac)
                except APIError as error:
                    if str(error) == "not_found":
                        raise Refused("device_changed") from None
                    raise
                if not hmac.compare_digest(row["snapshot"], _snapshot_seal(proof, before)):
                    raise Refused("device_changed")
                self._require_supported(intent, before)

                def check_policy():
                    if not self._current(row) or self.authorization(principal, row["kind"]) != row["policy"]:
                        raise Refused("stale_preview")

                check_policy()
                # Once claimed, the seal describes the expected result, not the before-state.
                expected = _snapshot_seal(proof, intent.expected(before))
                db.execute("UPDATE inventory_operation SET status='running', snapshot=? WHERE id=?", (expected, operation))
                # A mutation invalidates concurrent previews, even if a later write restores the old value.
                db.execute("UPDATE inventory_operation SET status='superseded', snapshot=NULL WHERE status='preview'")
            # The committed claim survives a crash or a lost response. Never replay a running operation.
            try:
                if intent.kind == "archive":
                    try:
                        self.archive_backups.create(operation, before)
                    except (OSError, sqlite3.Error, ValueError):
                        raise Refused("backup_unavailable") from None
                if intent.kind == "rename":
                    status = self.client.rename(before, intent.alias, before_write=check_policy).value
                else:
                    status = self.client.set_archived(before, intent.kind == "archive", before_write=check_policy).value
            except ChangeConflict:
                status = "conflict"
            except Refused as error:
                status = str(error)
            except (APIError, OSError):
                status = Outcome.UNKNOWN.value
            with closing(self._database()) as db, db:
                db.execute("UPDATE inventory_operation SET status=?, snapshot=? WHERE id=?",
                           (status, expected if status == Outcome.UNKNOWN.value else None, operation))
            return status
