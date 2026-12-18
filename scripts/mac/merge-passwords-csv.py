#!/usr/bin/env python3
"""Offline Chrome + Apple Passwords CSV merger producing a Bitwarden-ready CSV.

- Never prints passwords, usernames, or URLs to stdout/stderr.
- Deduplicates exact (host, username, password) matches while merging Notes and OTPAuth.
- Preserves conflicting passwords for the same (host, username) with a note tag so no credential is lost.
- Writes output with mode 0600.
"""

from __future__ import annotations

import argparse
import csv
import os
from pathlib import Path
from urllib.parse import urlparse

BITWARDEN_HEADER = [
    "folder",
    "favorite",
    "type",
    "name",
    "notes",
    "fields",
    "reprompt",
    "login_uri",
    "login_username",
    "login_password",
    "login_totp",
]


def normalize_host(url: str) -> str:
    raw = (url or "").strip()
    if not raw:
        return ""
    parsed = urlparse(raw if "://" in raw else f"https://{raw}")
    host = (parsed.hostname or raw).lower().strip(".")
    return host[4:] if host.startswith("www.") else host


def read_export(path: Path, source: str) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        if not reader.fieldnames:
            return rows
        fields = {f.strip().lower(): f for f in reader.fieldnames}

        def pick(rec: dict[str, str], *names: str) -> str:
            for n in names:
                key = fields.get(n)
                if key and rec.get(key):
                    return rec[key].strip()
            return ""

        for rec in reader:
            url = pick(rec, "url", "login_uri", "website")
            username = pick(rec, "username", "login_username")
            password = pick(rec, "password", "login_password")
            if not (url or username or password):
                continue
            name = pick(rec, "title", "name") or normalize_host(url) or "Untitled"
            notes = pick(rec, "notes", "note")
            totp = pick(rec, "otpauth", "login_totp", "totp")
            rows.append(
                {
                    "source": source,
                    "name": name,
                    "url": url,
                    "host": normalize_host(url),
                    "username": username,
                    "password": password,
                    "notes": notes,
                    "totp": totp,
                }
            )
    return rows


def merge_records(records: list[dict[str, str]]) -> tuple[list[dict[str, str]], dict[str, int]]:
    exact_map: dict[tuple[str, str, str], dict[str, str]] = {}
    order: list[tuple[str, str, str]] = []
    exact_dups = 0

    for rec in records:
        key = (rec["host"], rec["username"].lower(), rec["password"])
        if key in exact_map:
            exact_dups += 1
            existing = exact_map[key]
            if rec["totp"] and not existing["totp"]:
                existing["totp"] = rec["totp"]
            if rec["notes"] and rec["notes"] not in existing["notes"]:
                existing["notes"] = (existing["notes"] + "\n" + rec["notes"]).strip()
            if rec["url"] and not existing["url"]:
                existing["url"] = rec["url"]
            continue
        exact_map[key] = dict(rec)
        order.append(key)

    unique = [exact_map[k] for k in order]
    pair_counts: dict[tuple[str, str], int] = {}
    for rec in unique:
        pair = (rec["host"], rec["username"].lower())
        pair_counts[pair] = pair_counts.get(pair, 0) + 1

    conflicts = 0
    out: list[dict[str, str]] = []
    for rec in unique:
        pair = (rec["host"], rec["username"].lower())
        notes = rec["notes"]
        folder = ""
        if rec["host"] and pair_counts[pair] > 1:
            conflicts += 1
            folder = "Cakisan-Kontrol-Et"
            tag = f"[Kaynak: {rec['source']} — aynı site/kullanıcı için farklı şifre]"
            notes = f"{tag}\n{notes}".strip() if notes else tag
        out.append(
            {
                "folder": folder,
                "favorite": "",
                "type": "login",
                "name": rec["name"],
                "notes": notes,
                "fields": "",
                "reprompt": "0",
                "login_uri": rec["url"],
                "login_username": rec["username"],
                "login_password": rec["password"],
                "login_totp": rec["totp"],
            }
        )

    stats = {
        "total_in": len(records),
        "written": len(out),
        "exact_duplicates_removed": exact_dups,
        "password_conflicts_kept": conflicts,
    }
    return out, stats


def write_bitwarden_csv(path: Path, rows: list[dict[str, str]]) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.chmod(path, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=BITWARDEN_HEADER)
            writer.writeheader()
            writer.writerows(rows)
    except Exception:
        try:
            os.unlink(path)
        except OSError:
            pass
        raise


def main() -> int:
    ap = argparse.ArgumentParser(description="Merge Chrome and Apple Passwords CSV exports for Bitwarden.")
    ap.add_argument("--chrome", type=Path, help="Chrome passwords CSV path")
    ap.add_argument("--apple", type=Path, help="Apple Passwords CSV path")
    ap.add_argument("--out", type=Path, required=True, help="Output Bitwarden CSV path (written 0600)")
    args = ap.parse_args()

    if not args.chrome and not args.apple:
        ap.error("Provide at least one of --chrome or --apple")

    records: list[dict[str, str]] = []
    if args.chrome:
        records.extend(read_export(args.chrome, "chrome"))
    if args.apple:
        records.extend(read_export(args.apple, "apple"))

    merged, stats = merge_records(records)
    write_bitwarden_csv(args.out, merged)
    print(
        f"OK total_in={stats['total_in']} written={stats['written']} "
        f"exact_duplicates_removed={stats['exact_duplicates_removed']} "
        f"password_conflicts_kept={stats['password_conflicts_kept']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
