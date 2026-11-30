#!/usr/bin/env python3
"""Copy online application databases; verify the expected restore schema."""

import argparse
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import time


DATABASES = {
    "data/netalertx/db/app.db": ("Devices", "Settings"),
    "data/gatus/gatus.db": (),
    "openbot/openbot.db": ("projection_agents", "projection_agent_routines"),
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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("stage", "verify"))
    parser.add_argument("root", type=Path)
    parser.add_argument("--stage", type=Path)
    parser.add_argument("--openbot", type=Path)
    args = parser.parse_args()
    if args.action == "stage" and not args.stage:
        parser.error("--stage is required")
    os.umask(0o077)
    found = []
    for relative, expected in DATABASES.items():
        source = ((args.openbot / "openbot.db") if args.openbot and relative.startswith("openbot/")
                  else args.root / relative)
        if not source.exists():
            continue
        if args.action == "stage":
            target = args.stage / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            deadline = time.monotonic() + 60

            def check_deadline(_status, _remaining, _total):
                if time.monotonic() >= deadline:
                    raise TimeoutError("SQLite backup deadline exceeded")

            with closing(read(source)) as src, closing(sqlite3.connect(target)) as dst:
                src.backup(dst, pages=256, progress=check_deadline)
                dst.execute("PRAGMA journal_mode=DELETE")
        else:
            target = source
        verify(target, expected)
        found.append(relative)
        print(f"[recovery] verified {relative}")
    if args.action == "stage":
        (args.stage / "sqlite-manifest.txt").write_text("".join(f"{path}\n" for path in found))
    elif (manifest := args.root / "recovery" / "sqlite-manifest.txt").is_file():
        missing = set(manifest.read_text().splitlines()) - set(found)
        if missing:
            raise ValueError(f"Snapshot is missing {len(missing)} required application databases")
    else:
        print("[recovery] legacy snapshot: no SQLite manifest; verified databases present in the snapshot")


if __name__ == "__main__":
    main()
