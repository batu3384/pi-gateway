#!/usr/bin/env python3
"""Maintain NetAlertX names and archive stale, unidentified scan records."""
from __future__ import annotations

import argparse
import ipaddress
import json
import os
import re
import sqlite3
import sys
import time
import unicodedata
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from modem_inventory import _normalise_mac, load_modem_inventory

MANAGED = {"PG_MODEM", "PG_ALIAS", "PG_LOCAL"}
PLACEHOLDERS = {"", "?", "-", "(name not found)", "(unknown)", "unknown",
                "unknown device", "localhost", "n/a", "(unknown: locally administered)"}


def is_placeholder(value: str | None) -> bool:
    name = (value or "").strip()
    if name.casefold() in PLACEHOLDERS:
        return True
    if _normalise_mac(name) or re.fullmatch(r"(?:[0-9a-f]{4}\.){2}[0-9a-f]{4}", name, re.I):
        return True
    try:
        ipaddress.ip_address(name)
    except ValueError:
        return False
    return True


def clean_name(value: object) -> str:
    if not isinstance(value, str):
        return ""
    name = unicodedata.normalize("NFC", value).strip()
    if len(name) > 128 or is_placeholder(name):
        return ""
    # Network labels reach the upstream UI. Admit names, not markup or controls.
    if not any(ch.isalnum() for ch in name):
        return ""
    return name if all(ch.isalnum() or ch in " ._()-" for ch in name) else ""


def unicast_mac(value: object) -> str:
    mac = _normalise_mac(value)
    return mac if mac and mac != "00:00:00:00:00:00" and not int(mac[:2], 16) & 1 else ""


def modem_names(inventory: dict) -> tuple[set[str], dict[str, str]]:
    known = set()
    candidates: dict[str, set[str]] = {}
    for device in inventory["devices"]:
        mac = unicast_mac(device.get("mac"))
        if not mac:
            continue
        known.add(mac)
        name = clean_name(device.get("name") or device.get("label"))
        if name:
            candidates.setdefault(mac, set()).add(name)
    return known, {mac: next(iter(names)) for mac, names in candidates.items() if len(names) == 1}


def load_aliases(path: Path) -> dict[str, str]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("client aliases must be a MAC/IP-to-name object")
    return {mac: name for key, value in raw.items()
            if (mac := unicast_mac(key)) and (name := clean_name(value))}


def sync_names(con: sqlite3.Connection, names: dict[str, str], aliases: dict[str, str]) -> int:
    rows = con.execute(
        "SELECT devMac, devName, devNameSource, devSourcePlugin FROM Devices WHERE devIsArchived=0"
    ).fetchall()
    updates = []
    for raw_mac, current, source, scanner in rows:
        mac = unicast_mac(raw_mac)
        if not mac or source in {"USER", "LOCKED"}:
            continue
        if source not in MANAGED and not is_placeholder(current):
            continue
        if mac in aliases:
            new = aliases[mac], "PG_ALIAS"
        elif scanner == "local_MAC":
            new = "Pi Gateway", "PG_LOCAL"
        elif mac in names:
            new = names[mac], "PG_MODEM"
        else:
            continue
        if new != (current, source):
            updates.append((*new, raw_mac))
    con.executemany("UPDATE Devices SET devName=?, devNameSource=? WHERE devMac=?", updates)
    return len(updates)


def archive_candidates(con: sqlite3.Connection, known: set[str], cutoff: datetime) -> list[str]:
    rows = con.execute(
        """
        SELECT devMac, devName, devLastConnection FROM Devices
        WHERE devPresentLastScan=0 AND devIsArchived=0 AND devSourcePlugin='ARPSCAN'
          AND COALESCE(devNameSource, '') IN ('', 'NEWDEV', 'ARPSCAN')
          AND COALESCE(devFavorite, 0)=0 AND COALESCE(devAlertDown, 0)=0
          AND COALESCE(devStaticIP, 0)=0 AND COALESCE(devScan, 1)=1
          AND COALESCE(TRIM(devOwner), '')='' AND COALESCE(TRIM(devComments), '')=''
          AND COALESCE(TRIM(devType), '')='' AND COALESCE(TRIM(devGroup), '')=''
          AND COALESCE(TRIM(devLocation), '')=''
        """
    )
    candidates = []
    for raw_mac, name, last in rows:
        mac = unicast_mac(raw_mac)
        if not mac or not int(mac[:2], 16) & 2 or mac in known or not is_placeholder(name):
            continue
        try:
            seen = datetime.fromisoformat(last)
        except (TypeError, ValueError):
            continue
        if (seen if seen.tzinfo else seen.replace(tzinfo=cutoff.tzinfo)) <= cutoff:
            candidates.append(raw_mac)
    return candidates


def open_db(path: Path, mode: str) -> sqlite3.Connection:
    return sqlite3.connect(f"{path.resolve().as_uri()}?mode={mode}", uri=True, timeout=2)


def backup_db(con: sqlite3.Connection, path: Path, *, verify=None, timeout: float | None = None) -> None:
    deadline = None if timeout is None else time.monotonic() + timeout

    def expired():
        return deadline is not None and time.monotonic() >= deadline

    def check_backup_progress(*_):
        if expired():
            raise TimeoutError("NetAlertX backup timed out")

    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
    try:
        with closing(open_db(path, "rw")) as backup:
            con.backup(backup, pages=128, progress=check_backup_progress, sleep=0.05)
            if deadline is not None:
                backup.set_progress_handler(expired, 1000)
            # Publish a standalone copy even when the source is in WAL mode.
            if backup.execute("PRAGMA journal_mode=DELETE").fetchone() != ("delete",):
                raise ValueError("NetAlertX backup requires a standalone database")
            if backup.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise ValueError("NetAlertX backup failed integrity check")
            if verify is not None:
                verify(backup)
            check_backup_progress()
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("sync", "archive"))
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--snapshot", required=True)
    parser.add_argument("--aliases", type=Path, default=Path("/var/lib/pi-gateway/client-aliases.json"))
    parser.add_argument("--apply", action="store_true", help="apply archive (default: preview)")
    parser.add_argument("--backup", type=Path, help="new SQLite backup file required for archive --apply")
    args = parser.parse_args()
    if (args.apply or args.backup) and (args.action != "archive" or not (args.apply and args.backup)):
        parser.error("--apply and --backup must be used together with archive")

    inventory = load_modem_inventory(args.snapshot)
    known, names = modem_names(inventory)
    if not inventory["fresh"] or not known:
        print("[netalert-inventory] skipped: no fresh modem inventory with MAC addresses")
        return int(args.action == "archive")
    try:
        aliases = load_aliases(args.aliases)
        database = args.db.resolve(strict=True)
        writable = args.action == "sync" or args.apply
        if args.apply:
            with closing(open_db(database, "ro")) as source:
                backup_db(source, args.backup)
            print(f"[netalert-inventory] backup verified: {args.backup}", flush=True)
        with closing(open_db(database, "rw" if writable else "ro")) as con, con:
            if writable:
                # Evaluate and update under the same writer lock as NetAlertX.
                con.execute("BEGIN IMMEDIATE")
            if args.action == "sync":
                changed = sync_names(con, names, aliases)
            else:
                zone = con.execute("SELECT setValue FROM Settings WHERE setKey='TIMEZONE'").fetchone()
                if not zone or not zone[0]:
                    raise ValueError("NetAlertX TIMEZONE is missing")
                cutoff = datetime.now(ZoneInfo(zone[0])) - timedelta(days=30)
                candidates = archive_candidates(con, known | aliases.keys(), cutoff)
                if args.apply:
                    con.executemany("UPDATE Devices SET devIsArchived=1 WHERE devMac=?",
                                    ((mac,) for mac in candidates))
        if args.action == "archive":
            print(f"[netalert-inventory] {'archived' if args.apply else 'archive candidates'}: {len(candidates)}")
        elif changed:
            print(f"[netalert-inventory] names updated: {changed}")
        return 0
    except (OSError, ValueError, sqlite3.Error, ZoneInfoNotFoundError) as exc:
        print(f"[netalert-inventory] {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
