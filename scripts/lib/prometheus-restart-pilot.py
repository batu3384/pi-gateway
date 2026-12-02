"""Isolated restart contract; no CLI, SSH endpoint, or production executor."""

from contextlib import closing, contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import time


CONTAINER_ID = re.compile(r"[0-9a-f]{64}", re.ASCII)
OPERATION_ID = re.compile(r"[0-9a-f]{32}", re.ASCII)
PREVIEW_DURATION = 45
RETAIN_SECONDS = 86_400
MAX_ROWS = 512
MAX_REQUEST = 1024


def unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate field")
        result[key] = value
    return result


class Refused(RuntimeError):
    """The request must not trigger a restart."""


class NoRestartIssued(RuntimeError):
    """The executor rechecked its gates and did not dispatch to Docker."""


class RestartPilot:
    """One fixed target. The caller supplies an authenticated principal and local policy."""

    def __init__(self, directory: Path, identity, authorization, restart, verify, clock=time.time):
        if directory.is_symlink() or not directory.is_dir():
            raise ValueError("A private state directory is required")
        permissions = directory.stat()
        if permissions.st_uid != os.geteuid() or permissions.st_mode & 0o077:
            raise ValueError("A private state directory is required")
        self.directory = directory
        self.identity = identity
        self.authorization = authorization
        self.restart = restart
        self.verify = verify
        self.clock = clock

    def respond(self, principal: str, raw: bytes) -> dict:
        """The authenticated principal comes from the transport, never the request."""
        if len(raw) > MAX_REQUEST or not raw.endswith(b"\n") or b"\n" in raw[:-1]:
            return {"version": 1, "error": "invalid_request"}
        try:
            request = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_fields)
            if not isinstance(request, dict) or type(request.get("version")) is not int:
                raise ValueError
            if request["version"] != 1:
                return {"version": 1, "error": "unsupported_version"}
            action = request.get("action")
            if action == "preview" and set(request) == {"version", "action"}:
                result = self.preview(principal)
            elif (action in ("confirm", "status", "cancel") and set(request) == {"version", "action", "id"}
                  and isinstance(request["id"], str) and OPERATION_ID.fullmatch(request["id"])):
                operation = request["id"]
                commands = {"confirm": self.confirm, "status": self.status, "cancel": self.cancel}
                result = {"id": operation, "status": commands[action](principal, operation)}
            else:
                raise ValueError
        except (ValueError, RecursionError):
            return {"version": 1, "error": "invalid_request"}
        except Refused as error:
            return {"version": 1, "error": str(error)}
        except (OSError, sqlite3.Error):
            return {"version": 1, "error": "unavailable"}
        return {"version": 1, "action": action, **result}

    @contextmanager
    def database(self):
        with closing(sqlite3.connect(self.directory / "operations.db", timeout=2)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA synchronous=FULL")
            db.execute("""
                CREATE TABLE IF NOT EXISTS restart_operation (
                    id TEXT PRIMARY KEY, principal TEXT NOT NULL, policy TEXT NOT NULL,
                    container TEXT NOT NULL, expires REAL NOT NULL, status TEXT NOT NULL
                )
            """)
            yield db

    def preview(self, principal: str) -> dict:
        policy = self.authorization(principal)
        if not policy:
            raise Refused("not_authorized")
        with (self.directory / "restart.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise Refused("busy") from error
            container = self.identity()
            if not container or not CONTAINER_ID.fullmatch(container):
                raise Refused("unverified_target")
            operation = secrets.token_hex(16)
            now = self.clock()
            with self.database() as db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("DELETE FROM restart_operation WHERE status NOT IN ('running', 'unknown') AND expires < ?",
                           (now - RETAIN_SECONDS,))
                if db.execute("SELECT COUNT(*) FROM restart_operation").fetchone()[0] >= MAX_ROWS:
                    raise Refused("operation_limit")
                db.execute("INSERT INTO restart_operation VALUES (?, ?, ?, ?, ?, 'preview')",
                           (operation, principal, policy, container, now + PREVIEW_DURATION))
        return {"id": operation, "container": container, "expires": now + PREVIEW_DURATION, "status": "preview"}

    @staticmethod
    def find(db, principal, operation):
        if not OPERATION_ID.fullmatch(operation):
            raise Refused("unknown_operation")
        row = db.execute("SELECT * FROM restart_operation WHERE id = ? AND principal = ?",
                         (operation, principal)).fetchone()
        if row is None:
            raise Refused("unknown_operation")
        return row

    def status(self, principal: str, operation: str) -> str:
        if not self.authorization(principal):
            raise Refused("not_authorized")
        with self.database() as db:
            row = self.find(db, principal, operation)
            if row["status"] == "preview" and not self.current(row):
                return "expired"
            if row["status"] != "running":
                return row["status"]
        with (self.directory / "restart.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return "running"
            with self.database() as db:
                db.execute("UPDATE restart_operation SET status = 'unknown' WHERE id = ? AND status = 'running'",
                           (operation,))
                return self.find(db, principal, operation)["status"]

    def current(self, row) -> bool:
        now = self.clock()
        return row["expires"] - PREVIEW_DURATION <= now < row["expires"]

    def cancel(self, principal: str, operation: str) -> str:
        if not self.authorization(principal):
            raise Refused("not_authorized")
        with self.database() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self.find(db, principal, operation)
            if row["status"] != "preview":
                return row["status"]
            if not self.current(row):
                return "expired"
            db.execute("UPDATE restart_operation SET status = 'cancelled' WHERE id = ?", (operation,))
            return "cancelled"

    def confirm(self, principal: str, operation: str) -> str:
        if not self.authorization(principal):
            raise Refused("not_authorized")
        with (self.directory / "restart.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return self.status(principal, operation)
            with self.database() as db:
                db.execute("BEGIN IMMEDIATE")
                row = self.find(db, principal, operation)
                if row["status"] == "running":
                    db.execute("UPDATE restart_operation SET status = 'unknown' WHERE id = ?", (operation,))
                    return "unknown"
                if row["status"] != "preview":
                    return row["status"]
                if db.execute("SELECT 1 FROM restart_operation WHERE status IN ('running', 'unknown')").fetchone():
                    raise Refused("reconciliation_required")
                if self.authorization(principal) != row["policy"] or not self.current(row):
                    raise Refused("stale_preview")
                container = row["container"]
                if self.identity() != container:
                    raise Refused("target_changed")
                if self.authorization(principal) != row["policy"] or not self.current(row):
                    raise Refused("stale_preview")
                db.execute("UPDATE restart_operation SET status = 'running' WHERE id = ?", (operation,))
                # Restart changes the service generation even when its container ID stays the same.
                db.execute("UPDATE restart_operation SET status = 'superseded' WHERE status = 'preview'")
            # A committed running record is intentional even if the process dies before writing the result.
            try:
                self.restart(container)
                result = "verified" if self.verify(container) is True else "not_ready"
            except NoRestartIssued:
                result = "superseded"
            except Exception:
                result = "unknown"
            with self.database() as db:
                db.execute("UPDATE restart_operation SET status = ? WHERE id = ?", (result, operation))
            return result
