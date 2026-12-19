#!/usr/bin/env python3
"""Copy online application databases; verify the expected restore schema."""

import argparse
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import tempfile
import time


DATABASES = {
    "gateway/network-intel.db": ("devices", "events", "meta"),
    "data/netalertx/db/app.db": ("Devices", "Settings"),
    "data/gatus/gatus.db": (),
    "data/grafana/grafana.db": ("user", "dashboard"),
    "data/vaultwarden/db.sqlite3": ("users", "ciphers"),
    "openbot/openbot.db": ("projection_agents", "projection_agent_routines"),
    "openbot-fleet/spider/basvurular/spider.db": ("ilan", "basvuru", "manuel_aday"),
    "openbot-user/Shared/Data/agent-data.db": ("openbot_metadata",),
    "openbot-user/Shared/Data/personal-intel.db": (
        "expectations", "attention", "notices", "observations", "observer_state", "daily", "readiness", "items", "sessions",
    ),
    "openbot-user/Shared/Data/personal-ops.db": ("tasks", "mail_ledger", "calendar_events", "subscriptions", "sync_state"),
    "openbot-hermes/state.db": ("sessions", "messages"),
    "openbot-devin/sessions.db": ("sessions",),
}


def read(path):
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)


def verify(path, expected):
    with closing(read(path)) as con:
        if con.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise ValueError(f"SQLite consistency check failed: {path.name}")
        tables = {row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not tables or not set(expected) <= tables:
            raise ValueError(f"SQLite schema check failed: {path.name}")
        if path.name == "personal-ops.db" and con.execute(
            "SELECT 1 FROM sync_state WHERE key='task_history_v1'"
        ).fetchone() and not {"task_events", "gmail_queue", "reminder_outbox"} <= tables:
            raise ValueError("Missing personal operations history or queue")


def restored_file(root, relative):
    current = root
    if current.is_symlink():
        raise ValueError("Snapshot root must not be a symbolic link")
    for part in Path(relative).parts:
        current /= part
        if current.is_symlink():
            raise ValueError(f"Snapshot contains a symbolic link at {relative}")
    if current.exists() and not current.is_file():
        raise ValueError(f"Expected a regular snapshot file: {relative}")
    return current


def verify_user_files(root, database):
    with closing(read(database)) as con:
        for (path,) in con.execute("SELECT path FROM projection_attachments WHERE path LIKE '/%'"):
            _, marker, tail = path.partition("/OpenBot/Shared/Transfers/")
            if not marker or not tail or ".." in Path(tail).parts or tail.startswith("/"):
                raise ValueError("Unmapped OpenBot attachment path")
            if not restored_file(root, "openbot-user/Shared/Transfers/" + tail).is_file():
                raise ValueError("OpenBot attachment missing from restore")
        for (path,) in con.execute("SELECT json_extract(agent_json,'$.workspacePath') FROM projection_agents"):
            if not path:
                continue
            for prefix, target in (("/OpenBot/Agents/", "openbot-user/Agents"), ("/fleet/", "openbot-fleet")):
                _, marker, tail = path.partition(prefix)
                if marker and tail and "/" not in tail and tail not in (".", ".."):
                    directory = root / target / tail
                    if any(p.is_symlink() for p in (root / target.split("/")[0], root / target, directory)):
                        raise ValueError("Unexpected workspace alias in restore")
                    if not directory.is_dir() or not any(directory.iterdir()):
                        raise ValueError("Missing or empty OpenBot workspace")
                    break
            else:
                raise ValueError("Unmapped OpenBot workspace")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("stage", "verify"))
    parser.add_argument("root", type=Path)
    parser.add_argument("--stage", type=Path)
    parser.add_argument("--openbot", type=Path)
    parser.add_argument("--native", type=Path)
    parser.add_argument("--gateway-state", type=Path)
    parser.add_argument("--require", action="append", choices=DATABASES, default=[])
    parser.add_argument("--only", action="append", choices=DATABASES, default=[])
    parser.add_argument("--exclude", action="append", choices=DATABASES, default=[])
    parser.add_argument("--append-manifest", action="store_true")
    args = parser.parse_args()
    if args.action == "stage" and not args.stage:
        parser.error("--stage is required")
    if args.action == "verify" and restored_file(args.root, "recovery/sqlite-missing-required.txt").exists():
        raise ValueError("Incomplete snapshot: required database staging failed")
    os.umask(0o077)
    found = []
    required = set(args.require)
    only = set(args.only)
    excluded = set(args.exclude)
    native_roots = {
        "openbot-fleet": "fleet",
        "openbot-user": "OpenBot",
        "openbot-hermes": "hermes",
        "openbot-devin": "devin-cli",
    }
    for relative, expected in DATABASES.items():
        if only and relative not in only:
            continue
        if relative in excluded:
            continue
        if args.action == "verify":
            source = restored_file(args.root, relative)
            for suffix in ("-wal", "-shm", "-journal"):
                restored_file(args.root, relative + suffix)
        elif relative.startswith("gateway/"):
            if not args.gateway_state:
                continue
            source = restored_file(args.gateway_state, relative.split("/", 1)[1])
        elif relative.split("/")[0] in native_roots:
            if not args.native:
                continue
            prefix, tail = relative.split("/", 1)
            source = restored_file(args.native, native_roots[prefix] + "/" + tail)
        else:
            source = ((args.openbot / "openbot.db") if args.openbot and relative.startswith("openbot/")
                      else args.root / relative)
        if not source.exists():
            continue
        t0 = time.monotonic()
        if args.action == "stage":
            target = args.stage / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            timeout_sec = max(30, int(os.environ.get("SQLITE_BACKUP_TIMEOUT_SEC", "180")))
            deadline = time.monotonic() + timeout_sec

            def check_deadline(_status, _remaining, _total, rel=relative, limit=deadline):
                if time.monotonic() >= limit:
                    raise TimeoutError(f"SQLite backup deadline exceeded: {rel}")

            with closing(read(source)) as src, closing(sqlite3.connect(target)) as dst:
                dst.execute("PRAGMA synchronous=OFF")
                mode_row = src.execute("PRAGMA journal_mode").fetchone()
                is_wal = bool(mode_row and str(mode_row[0]).lower() == "wal")
                if is_wal:
                    # WAL readers do not block writers; pages=-1 keeps a single MVCC snapshot and avoids write-restart livelocks.
                    src.backup(dst, pages=-1)
                else:
                    src.backup(dst, pages=1024, sleep=0.05, progress=check_deadline)
                dst.execute("PRAGMA journal_mode=DELETE")
                dst.execute("PRAGMA synchronous=FULL")
        else:
            target = source
        verify(target, expected)
        found.append(relative)
        elapsed = time.monotonic() - t0
        size_mib = target.stat().st_size / (1024 * 1024)
        print(f"[recovery] verified {relative} ({elapsed:.1f}s, {size_mib:.1f} MiB)")
    if not found or required.difference(found):
        raise ValueError("No application databases or missing required database")
    if args.action == "stage":
        manifest_path = args.stage / "sqlite-manifest.txt"
        merged = []
        if args.append_manifest and manifest_path.is_file():
            merged.extend(ln.strip() for ln in manifest_path.read_text(encoding="utf-8").splitlines() if ln.strip())
        for path in found:
            if path not in merged:
                merged.append(path)
        # An interrupted auxiliary stage must not truncate the critical database manifest.
        with tempfile.NamedTemporaryFile(mode="w", dir=args.stage, delete=False, encoding="ascii") as tmp:
            if os.geteuid() == 0:
                owner = args.stage.stat()
                os.fchown(tmp.fileno(), owner.st_uid, owner.st_gid)
            tmp.writelines(f"{path}\n" for path in merged)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp.name, manifest_path)
    else:
        manifest = restored_file(args.root, "recovery/sqlite-manifest.txt")
        if not manifest.is_file() and "openbot-user/Shared/Data/agent-data.db" not in found:
            print("[recovery] legacy snapshot: no SQLite manifest; verified databases present in the snapshot")
            return
        with manifest.open("rb") as source:
            raw = source.read(1025)
        if len(raw) > 1024:
            raise ValueError("SQLite manifest exceeds size limit")
        entries = raw.decode("ascii").splitlines()
        if sorted(entries) != sorted(found):
            raise ValueError("SQLite manifest does not match restored application databases")
        if "openbot-user/Shared/Data/agent-data.db" in found or (args.root / "openbot-user").exists():
            verify_user_files(args.root, restored_file(args.root, "openbot/openbot.db"))


if __name__ == "__main__":
    main()
