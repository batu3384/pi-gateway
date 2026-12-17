#!/usr/bin/env python3
"""Central SQLite personal-ops store: Gmail ledger, tasks, reminders, calendar conflicts & subscriptions.

Stdlib-only, privacy-first (no raw email bodies or OTPs persisted), designed for 4 GiB Pi 4B.
Works immediately with Iron's OpenBot Gmail MCP ingestion AND supports optional standalone
read-only Google Gmail (`history.list` + 404 fallback) & Calendar REST sync when OAuth credentials exist.
"""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid
from zoneinfo import ZoneInfo

TZ_NAME = "Europe/Istanbul"
TZ = ZoneInfo(TZ_NAME)
DEFAULT_DB = Path(
    os.environ.get(
        "PERSONAL_OPS_DB",
        "/mnt/ssd/openbot-native/OpenBot/Shared/Data/personal-ops.db",
    )
)
DEFAULT_OAUTH_FILE = Path(
    os.environ.get(
        "PERSONAL_OPS_GOOGLE_OAUTH",
        "/mnt/ssd/openbot-native/config/google-readonly-oauth.json",
    )
)

VALID_SOURCES = ("gmail", "spider", "dijitaluni", "calendar", "iron", "falcon", "cipher", "jarvis", "user")
VALID_OWNERS = ("iron", "spider", "dijitaluni", "cipher", "falcon", "jarvis", "ultron")
VALID_PRIORITIES = ("critical", "high", "medium", "low")
VALID_CATEGORIES = (
    "interview", "career", "exam", "academic", "security",
    "billing", "subscription", "reply_needed", "waiting_reply", "personal", "general",
)
VALID_STATUSES = (
    "new", "analyzed", "action_needed", "waiting_user_reply",
    "waiting_other", "scheduled", "done", "cancelled",
)

# Relative lead times before due_at (descending) for smart reminders.
REMINDER_LEAD_MINUTES = {
    "interview": (24 * 60, 120, 15),
    "exam": (48 * 60, 24 * 60, 180),
    "academic": (24 * 60, 120),
    "billing": (72 * 60, 24 * 60),
    "subscription": (7 * 24 * 60, 24 * 60),
    "security": (60, 0),
    "career": (24 * 60, 180),
    "reply_needed": (24 * 60, 180),
}

# Strip verification codes / OTP digits / bearer tokens before persisting summaries.
_SECRET_PATTERNS = (
    re.compile(r"(?i)\b(?:otp|doğrulama\s*kodu|verification\s*code|security\s*code|passcode|pin)\b[^\n]{0,24}?\b\d{4,8}\b"),
    re.compile(r"(?i)\b(?:bearer|token|password|parola|secret|api[_-]?key)\s*[:=]\s*\S+"),
)

SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;
PRAGMA busy_timeout = 5000;

CREATE TABLE IF NOT EXISTS tasks (
    task_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    source TEXT NOT NULL,
    source_ref TEXT,
    owner_agent TEXT NOT NULL DEFAULT 'iron',
    priority TEXT NOT NULL DEFAULT 'medium',
    category TEXT NOT NULL DEFAULT 'general',
    status TEXT NOT NULL DEFAULT 'action_needed',
    due_at TEXT,
    next_remind_at TEXT,
    last_reminded_at TEXT,
    remind_count INTEGER NOT NULL DEFAULT 0,
    summary TEXT NOT NULL DEFAULT '',
    evidence TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(source, source_ref)
);

CREATE TABLE IF NOT EXISTS mail_ledger (
    message_id TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL DEFAULT '',
    received_at TEXT NOT NULL,
    sender_domain TEXT NOT NULL DEFAULT '',
    sender_label TEXT NOT NULL DEFAULT '',
    subject_short TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT 'general',
    priority TEXT NOT NULL DEFAULT 'low',
    was_read_in_gmail INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL DEFAULT 'analyzed',
    routed_to TEXT NOT NULL DEFAULT 'iron',
    task_id TEXT,
    summary TEXT NOT NULL DEFAULT '',
    notified_at TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS calendar_events (
    event_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    start_at TEXT NOT NULL,
    end_at TEXT NOT NULL,
    location TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'google_calendar',
    status TEXT NOT NULL DEFAULT 'confirmed',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS subscriptions (
    sub_key TEXT PRIMARY KEY,
    vendor TEXT NOT NULL,
    amount REAL NOT NULL DEFAULT 0,
    currency TEXT NOT NULL DEFAULT 'TRY',
    cadence TEXT NOT NULL DEFAULT 'monthly',
    next_renewal_at TEXT,
    trial_ends_at TEXT,
    price_changed INTEGER NOT NULL DEFAULT 0,
    last_amount REAL,
    source_message_id TEXT,
    status TEXT NOT NULL DEFAULT 'active',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sync_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_tasks_status_due ON tasks(status, due_at);
CREATE INDEX IF NOT EXISTS idx_tasks_remind ON tasks(status, next_remind_at);
CREATE INDEX IF NOT EXISTS idx_mail_thread ON mail_ledger(thread_id);
CREATE INDEX IF NOT EXISTS idx_mail_state ON mail_ledger(state, priority);
CREATE INDEX IF NOT EXISTS idx_cal_window ON calendar_events(status, start_at, end_at);
"""


def now_iso(override: str | None = None) -> str:
    if override:
        return parse_dt(override).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_dt(value: str) -> datetime:
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    dt = datetime.fromisoformat(raw)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TZ)
    return dt


def sanitize_text(text: str, max_len: int = 240) -> str:
    cleaned = re.sub(r"\s+", " ", (text or "").strip())
    for pat in _SECRET_PATTERNS:
        cleaned = pat.sub("[REDACTED]", cleaned)
    return cleaned[:max_len]


def extract_domain(sender: str) -> str:
    match = re.search(r"@([A-Za-z0-9.-]+)", sender or "")
    return match.group(1).lower() if match else ""


def compute_next_reminder(
    category: str,
    due_at: str | None,
    status: str,
    now_dt: datetime,
    last_reminded_at: str | None = None,
) -> str | None:
    if status in ("done", "cancelled"):
        return None
    last_dt = parse_dt(last_reminded_at).astimezone(timezone.utc) if last_reminded_at else None
    if due_at:
        due_dt = parse_dt(due_at).astimezone(timezone.utc)
        leads = REMINDER_LEAD_MINUTES.get(category, (24 * 60, 120))
        candidates = [due_dt - timedelta(minutes=m) for m in leads]
        for cand in candidates:
            if last_dt is not None and cand <= last_dt:
                continue
            if cand >= now_dt:
                return cand.strftime("%Y-%m-%dT%H:%M:%SZ")
        # If due is imminent/overdue and not yet reminded after the last lead step, remind now.
        if due_dt >= now_dt - timedelta(hours=24):
            if last_dt is None or last_dt < now_dt - timedelta(hours=6):
                return now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        return None
    if status in ("action_needed", "waiting_user_reply") and category in ("reply_needed", "interview", "security"):
        base = last_dt or now_dt
        nxt = base + timedelta(hours=24 if category != "security" else 2)
        return nxt.strftime("%Y-%m-%dT%H:%M:%SZ")
    return None


def connect(db_path: Path, readonly: bool = False) -> sqlite3.Connection:
    if not readonly:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(str(db_path), timeout=5)
        con.row_factory = sqlite3.Row
        con.executescript(SCHEMA_SQL)
        # Seed shadow_mode=1 once if missing so DijitalUni flow is protected during week 1.
        stamp = now_iso()
        con.execute(
            "INSERT OR IGNORE INTO sync_state (key, value, updated_at) VALUES ('shadow_mode', '1', ?)",
            (stamp,),
        )
        con.commit()
        return con
    con = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
    con.row_factory = sqlite3.Row
    return con


def get_state(con: sqlite3.Connection, key: str, default: str = "") -> str:
    row = con.execute("SELECT value FROM sync_state WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def set_state(con: sqlite3.Connection, key: str, value: str, stamp: str | None = None) -> None:
    con.execute(
        """INSERT INTO sync_state (key, value, updated_at) VALUES (?, ?, ?)
           ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at""",
        (key, str(value), stamp or now_iso()),
    )


def upsert_task(
    con: sqlite3.Connection,
    *,
    title: str,
    source: str,
    source_ref: str | None,
    owner_agent: str = "iron",
    priority: str = "medium",
    category: str = "general",
    status: str = "action_needed",
    due_at: str | None = None,
    summary: str = "",
    evidence: str = "",
    now_str: str | None = None,
) -> dict:
    if source not in VALID_SOURCES:
        raise ValueError(f"invalid source: {source}")
    if owner_agent not in VALID_OWNERS:
        raise ValueError(f"invalid owner_agent: {owner_agent}")
    if priority not in VALID_PRIORITIES:
        raise ValueError(f"invalid priority: {priority}")
    if category not in VALID_CATEGORIES:
        raise ValueError(f"invalid category: {category}")
    if status not in VALID_STATUSES:
        raise ValueError(f"invalid status: {status}")

    stamp = now_iso(now_str)
    now_dt = parse_dt(stamp).astimezone(timezone.utc)
    norm_due = parse_dt(due_at).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if due_at else None
    clean_title = sanitize_text(title, 180)
    clean_summary = sanitize_text(summary, 320)
    clean_evidence = sanitize_text(evidence, 240)

    existing = None
    if source_ref:
        existing = con.execute(
            "SELECT * FROM tasks WHERE source=? AND source_ref=?",
            (source, source_ref),
        ).fetchone()

    if existing:
        task_id = existing["task_id"]
        # Preserve terminal status unless explicitly reopened by caller with non-default status.
        final_status = status
        due_changed = existing["due_at"] != norm_due
        last_rem = None if due_changed else existing["last_reminded_at"]
        nxt = compute_next_reminder(category, norm_due, final_status, now_dt, last_rem)
        con.execute(
            """UPDATE tasks SET title=?, owner_agent=?, priority=?, category=?, status=?,
               due_at=?, next_remind_at=?, summary=?, evidence=?, updated_at=?
               WHERE task_id=?""",
            (
                clean_title, owner_agent, priority, category, final_status,
                norm_due, nxt, clean_summary or existing["summary"],
                clean_evidence or existing["evidence"], stamp, task_id,
            ),
        )
        action = "updated"
    else:
        task_id = f"tsk-{uuid.uuid4().hex[:12]}"
        nxt = compute_next_reminder(category, norm_due, status, now_dt, None)
        con.execute(
            """INSERT INTO tasks (
                   task_id, title, source, source_ref, owner_agent, priority, category,
                   status, due_at, next_remind_at, last_reminded_at, remind_count,
                   summary, evidence, created_at, updated_at
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, 0, ?, ?, ?, ?)""",
            (
                task_id, clean_title, source, source_ref, owner_agent, priority, category,
                status, norm_due, nxt, clean_summary, clean_evidence, stamp, stamp,
            ),
        )
        action = "created"

    row = con.execute("SELECT * FROM tasks WHERE task_id=?", (task_id,)).fetchone()
    return {"action": action, "task": dict(row)}


def set_task_status(
    con: sqlite3.Connection,
    task_id: str,
    status: str,
    evidence: str = "",
    now_str: str | None = None,
) -> dict:
    if status not in VALID_STATUSES:
        raise ValueError(f"invalid status: {status}")
    row = con.execute("SELECT * FROM tasks WHERE task_id=?", (task_id,)).fetchone()
    if not row:
        raise KeyError(f"task not found: {task_id}")
    stamp = now_iso(now_str)
    now_dt = parse_dt(stamp).astimezone(timezone.utc)
    nxt = None if status in ("done", "cancelled") else compute_next_reminder(
        row["category"], row["due_at"], status, now_dt, row["last_reminded_at"]
    )
    con.execute(
        """UPDATE tasks SET status=?, next_remind_at=?, evidence=?, updated_at=? WHERE task_id=?""",
        (status, nxt, sanitize_text(evidence, 240) or row["evidence"], stamp, task_id),
    )
    if status in ("done", "cancelled"):
        con.execute(
            "UPDATE mail_ledger SET state='done', updated_at=? WHERE task_id=?",
            (stamp, task_id),
        )
    updated = con.execute("SELECT * FROM tasks WHERE task_id=?", (task_id,)).fetchone()
    return dict(updated)


def ingest_mail(
    con: sqlite3.Connection,
    *,
    message_id: str,
    thread_id: str,
    received_at: str,
    sender: str,
    subject: str,
    category: str,
    priority: str,
    was_read: bool = False,
    routed_to: str = "iron",
    summary: str = "",
    due_at: str | None = None,
    create_task: bool = False,
    task_status: str = "action_needed",
    now_str: str | None = None,
) -> dict:
    if category not in VALID_CATEGORIES:
        raise ValueError(f"invalid category: {category}")
    if priority not in VALID_PRIORITIES:
        raise ValueError(f"invalid priority: {priority}")
    if routed_to not in (*VALID_OWNERS, "none"):
        raise ValueError(f"invalid routed_to: {routed_to}")

    stamp = now_iso(now_str)
    norm_recv = parse_dt(received_at).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    domain = extract_domain(sender)
    clean_sender = sanitize_text(sender, 120)
    clean_subj = sanitize_text(subject, 160)
    clean_summary = sanitize_text(summary, 300)

    # Protect DijitalUni shadow comparison: never double-notify during shadow_mode=1.
    shadow = get_state(con, "shadow_mode", "1") == "1"
    is_dijitaluni = routed_to == "dijitaluni" or "dijitaluniversiteplatformu.org" in domain
    if is_dijitaluni and routed_to == "iron":
        routed_to = "dijitaluni"

    existing = con.execute("SELECT * FROM mail_ledger WHERE message_id=?", (message_id,)).fetchone()
    if existing:
        return {
            "deduplicated": True,
            "shadow_suppressed": False,
            "mail": dict(existing),
            "task": None,
        }

    # Check if this message is a new reply in an already-tracked thread.
    prev_in_thread = con.execute(
        "SELECT message_id, task_id FROM mail_ledger WHERE thread_id=? ORDER BY received_at DESC LIMIT 1",
        (thread_id,),
    ).fetchone() if thread_id else None

    task_res = None
    task_id = prev_in_thread["task_id"] if prev_in_thread else None
    should_create = create_task or priority in ("critical", "high")
    shadow_suppressed = bool(shadow and is_dijitaluni)

    if should_create and not shadow_suppressed:
        owner = routed_to if routed_to in VALID_OWNERS else "iron"
        task_res = upsert_task(
            con,
            title=clean_subj or f"Mail ({domain or 'gmail'})",
            source="gmail",
            source_ref=thread_id or message_id,
            owner_agent=owner,
            priority=priority,
            category=category,
            status=task_status,
            due_at=due_at,
            summary=clean_summary,
            evidence=f"gmail:{message_id}",
            now_str=stamp,
        )
        task_id = task_res["task"]["task_id"]

    state = "shadow_logged" if shadow_suppressed else ("task_created" if task_id else "analyzed")
    con.execute(
        """INSERT INTO mail_ledger (
               message_id, thread_id, received_at, sender_domain, sender_label,
               subject_short, category, priority, was_read_in_gmail, state,
               routed_to, task_id, summary, notified_at, updated_at
           ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?)""",
        (
            message_id, thread_id, norm_recv, domain, clean_sender, clean_subj,
            category, priority, 1 if was_read else 0, state, routed_to,
            task_id, clean_summary, stamp,
        ),
    )
    set_state(con, "gmail_last_ok_at", stamp, stamp)
    set_state(con, "gmail_last_error", "", stamp)
    mail_row = con.execute("SELECT * FROM mail_ledger WHERE message_id=?", (message_id,)).fetchone()
    return {
        "deduplicated": False,
        "thread_reply": bool(prev_in_thread),
        "shadow_suppressed": shadow_suppressed,
        "mail": dict(mail_row),
        "task": task_res["task"] if task_res else None,
    }


def upsert_calendar_event(
    con: sqlite3.Connection,
    *,
    event_id: str,
    title: str,
    start_at: str,
    end_at: str,
    location: str = "",
    source: str = "google_calendar",
    status: str = "confirmed",
    now_str: str | None = None,
) -> dict:
    stamp = now_iso(now_str)
    s_iso = parse_dt(start_at).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    e_iso = parse_dt(end_at).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if e_iso < s_iso:
        raise ValueError("end_at must be >= start_at")
    con.execute(
        """INSERT INTO calendar_events (event_id, title, start_at, end_at, location, source, status, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(event_id) DO UPDATE SET title=excluded.title, start_at=excluded.start_at,
               end_at=excluded.end_at, location=excluded.location, source=excluded.source,
               status=excluded.status, updated_at=excluded.updated_at""",
        (event_id, sanitize_text(title, 180), s_iso, e_iso, sanitize_text(location, 120), source, status, stamp),
    )
    set_state(con, "calendar_last_ok_at", stamp, stamp)
    return dict(con.execute("SELECT * FROM calendar_events WHERE event_id=?", (event_id,)).fetchone())


def find_calendar_conflicts(
    con: sqlite3.Connection,
    hours: int = 72,
    now_str: str | None = None,
) -> list[dict]:
    now_dt = parse_dt(now_iso(now_str)).astimezone(timezone.utc)
    end_dt = now_dt + timedelta(hours=hours)
    s_win = now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    e_win = end_dt.strftime("%Y-%m-%dT%H:%M:%SZ")

    events = [
        dict(r)
        for r in con.execute(
            """SELECT * FROM calendar_events
               WHERE status != 'cancelled' AND end_at >= ? AND start_at <= ?
               ORDER BY start_at ASC""",
            (s_win, e_win),
        )
    ]
    conflicts: list[dict] = []
    # 1. Event vs Event overlap
    for i in range(len(events)):
        a_s = parse_dt(events[i]["start_at"]).astimezone(timezone.utc)
        a_e = parse_dt(events[i]["end_at"]).astimezone(timezone.utc)
        for j in range(i + 1, len(events)):
            b_s = parse_dt(events[j]["start_at"]).astimezone(timezone.utc)
            b_e = parse_dt(events[j]["end_at"]).astimezone(timezone.utc)
            if b_s < a_e and a_s < b_e:
                conflicts.append({
                    "kind": "event_overlap",
                    "item_a": {"id": events[i]["event_id"], "title": events[i]["title"], "start_at": events[i]["start_at"], "end_at": events[i]["end_at"]},
                    "item_b": {"id": events[j]["event_id"], "title": events[j]["title"], "start_at": events[j]["start_at"], "end_at": events[j]["end_at"]},
                })

    # 2. Due Task (interview/exam/academic) vs Calendar Event overlap (±30 min window around due_at)
    tasks = [
        dict(r)
        for r in con.execute(
            """SELECT * FROM tasks
               WHERE status NOT IN ('done', 'cancelled')
                 AND due_at IS NOT NULL AND due_at >= ? AND due_at <= ?
                 AND category IN ('interview', 'exam', 'academic')""",
            (s_win, e_win),
        )
    ]
    for task in tasks:
        t_dt = parse_dt(task["due_at"]).astimezone(timezone.utc)
        t_end = t_dt + timedelta(minutes=60)
        for ev in events:
            e_s = parse_dt(ev["start_at"]).astimezone(timezone.utc)
            e_e = parse_dt(ev["end_at"]).astimezone(timezone.utc)
            if t_dt < e_e and e_s < t_end:
                conflicts.append({
                    "kind": "task_event_overlap",
                    "task": {"task_id": task["task_id"], "title": task["title"], "due_at": task["due_at"], "category": task["category"]},
                    "event": {"id": ev["event_id"], "title": ev["title"], "start_at": ev["start_at"], "end_at": ev["end_at"]},
                })
    return conflicts


def upsert_subscription(
    con: sqlite3.Connection,
    *,
    vendor: str,
    amount: float,
    currency: str = "TRY",
    cadence: str = "monthly",
    next_renewal_at: str | None = None,
    trial_ends_at: str | None = None,
    source_message_id: str | None = None,
    status: str = "active",
    now_str: str | None = None,
) -> dict:
    stamp = now_iso(now_str)
    sub_key = re.sub(r"[^a-z0-9]+", "-", vendor.strip().lower()).strip("-") or "unknown"
    prev = con.execute("SELECT * FROM subscriptions WHERE sub_key=?", (sub_key,)).fetchone()
    price_changed = 0
    last_amount = None
    if prev and prev["amount"] is not None and abs(float(prev["amount"]) - float(amount)) >= 0.01:
        price_changed = 1
        last_amount = float(prev["amount"])
    elif prev:
        price_changed = prev["price_changed"]
        last_amount = prev["last_amount"]

    ren_iso = parse_dt(next_renewal_at).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if next_renewal_at else None
    tri_iso = parse_dt(trial_ends_at).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if trial_ends_at else None
    con.execute(
        """INSERT INTO subscriptions (
               sub_key, vendor, amount, currency, cadence, next_renewal_at, trial_ends_at,
               price_changed, last_amount, source_message_id, status, updated_at
           ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(sub_key) DO UPDATE SET vendor=excluded.vendor, amount=excluded.amount,
               currency=excluded.currency, cadence=excluded.cadence,
               next_renewal_at=COALESCE(excluded.next_renewal_at, subscriptions.next_renewal_at),
               trial_ends_at=COALESCE(excluded.trial_ends_at, subscriptions.trial_ends_at),
               price_changed=excluded.price_changed, last_amount=excluded.last_amount,
               source_message_id=COALESCE(excluded.source_message_id, subscriptions.source_message_id),
               status=excluded.status, updated_at=excluded.updated_at""",
        (
            sub_key, sanitize_text(vendor, 80), float(amount), currency.upper()[:8],
            cadence, ren_iso, tri_iso, price_changed, last_amount, source_message_id, status, stamp,
        ),
    )
    return dict(con.execute("SELECT * FROM subscriptions WHERE sub_key=?", (sub_key,)).fetchone())


def get_due_reminders(
    con: sqlite3.Connection,
    now_str: str | None = None,
    mark_reminded: bool = False,
) -> list[dict]:
    stamp = now_iso(now_str)
    now_dt = parse_dt(stamp).astimezone(timezone.utc)
    rows = [
        dict(r)
        for r in con.execute(
            """SELECT * FROM tasks
               WHERE status NOT IN ('done', 'cancelled')
                 AND next_remind_at IS NOT NULL AND next_remind_at <= ?
               ORDER BY CASE priority WHEN 'critical' THEN 0 WHEN 'high' THEN 1 WHEN 'medium' THEN 2 ELSE 3 END,
                        next_remind_at ASC""",
            (stamp,),
        )
    ]
    if mark_reminded and rows:
        for r in rows:
            nxt = compute_next_reminder(r["category"], r["due_at"], r["status"], now_dt, stamp)
            con.execute(
                """UPDATE tasks SET last_reminded_at=?, next_remind_at=?, remind_count=remind_count+1, updated_at=?
                   WHERE task_id=?""",
                (stamp, nxt, stamp, r["task_id"]),
            )
    return rows


def sync_health(con: sqlite3.Connection, max_age_min: int = 90, now_str: str | None = None) -> dict:
    now_dt = parse_dt(now_iso(now_str)).astimezone(timezone.utc)
    gmail_ok = get_state(con, "gmail_last_ok_at", "")
    gmail_err = get_state(con, "gmail_last_error", "")
    cal_ok = get_state(con, "calendar_last_ok_at", "")
    shadow = get_state(con, "shadow_mode", "1") == "1"

    gmail_age_min = None
    gmail_status = "uninitialized"
    if gmail_ok:
        gmail_age_min = round((now_dt - parse_dt(gmail_ok).astimezone(timezone.utc)).total_seconds() / 60.0, 1)
        gmail_status = "error" if gmail_err else ("stale" if gmail_age_min > max_age_min else "ok")
    elif gmail_err:
        gmail_status = "error"

    open_tasks = con.execute("SELECT count(*) FROM tasks WHERE status NOT IN ('done', 'cancelled')").fetchone()[0]
    unnotified = con.execute(
        "SELECT count(*) FROM mail_ledger WHERE notified_at IS NULL AND state IN ('analyzed', 'task_created') AND priority IN ('critical', 'high')"
    ).fetchone()[0]

    return {
        "checked_at": now_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "gmail_status": gmail_status,
        "gmail_last_ok_at": gmail_ok or None,
        "gmail_age_min": gmail_age_min,
        "gmail_last_error": gmail_err or None,
        "calendar_last_ok_at": cal_ok or None,
        "shadow_mode": shadow,
        "open_tasks": open_tasks,
        "unnotified_high_mails": unnotified,
    }


def build_brief(con: sqlite3.Connection, hours: int = 48, now_str: str | None = None) -> dict:
    stamp = now_iso(now_str)
    now_dt = parse_dt(stamp).astimezone(timezone.utc)
    horizon = (now_dt + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
    sub_horizon = (now_dt + timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ")

    open_tasks = [
        dict(r)
        for r in con.execute(
            """SELECT * FROM tasks
               WHERE status NOT IN ('done', 'cancelled')
               ORDER BY CASE priority WHEN 'critical' THEN 0 WHEN 'high' THEN 1 WHEN 'medium' THEN 2 ELSE 3 END,
                        COALESCE(due_at, '9999-12-31T00:00:00Z') ASC
               LIMIT 15"""
        )
    ]
    upcoming_events = [
        dict(r)
        for r in con.execute(
            """SELECT * FROM calendar_events
               WHERE status != 'cancelled' AND end_at >= ? AND start_at <= ?
               ORDER BY start_at ASC LIMIT 10""",
            (stamp, horizon),
        )
    ]
    unnotified_mails = [
        dict(r)
        for r in con.execute(
            """SELECT * FROM mail_ledger
               WHERE notified_at IS NULL AND state IN ('analyzed', 'task_created')
                 AND priority IN ('critical', 'high', 'medium')
               ORDER BY CASE priority WHEN 'critical' THEN 0 WHEN 'high' THEN 1 ELSE 2 END,
                        received_at DESC LIMIT 10"""
        )
    ]
    sub_alerts = [
        dict(r)
        for r in con.execute(
            """SELECT * FROM subscriptions
               WHERE status != 'cancelled'
                 AND (price_changed = 1
                      OR (trial_ends_at IS NOT NULL AND trial_ends_at <= ?)
                      OR (next_renewal_at IS NOT NULL AND next_renewal_at <= ?))
               ORDER BY COALESCE(trial_ends_at, next_renewal_at, '9999-12-31T00:00:00Z') ASC""",
            (sub_horizon, sub_horizon),
        )
    ]
    return {
        "generated_at": stamp,
        "timezone": TZ_NAME,
        "health": sync_health(con, now_str=stamp),
        "due_reminders": get_due_reminders(con, now_str=stamp, mark_reminded=False),
        "conflicts": find_calendar_conflicts(con, hours=hours, now_str=stamp),
        "open_tasks": open_tasks,
        "upcoming_events": upcoming_events,
        "unnotified_mails": unnotified_mails,
        "subscription_alerts": sub_alerts,
    }


def _refresh_google_token(oauth_path: Path) -> str:
    data = json.loads(oauth_path.read_text(encoding="utf-8"))
    if data.get("access_token") and data.get("expires_at"):
        if parse_dt(data["expires_at"]).astimezone(timezone.utc) > datetime.now(timezone.utc) + timedelta(seconds=90):
            return data["access_token"]
    payload = urllib.parse.urlencode({
        "client_id": data["client_id"],
        "client_secret": data["client_secret"],
        "refresh_token": data["refresh_token"],
        "grant_type": "refresh_token",
    }).encode("utf-8")
    req = urllib.request.Request("https://oauth2.googleapis.com/token", data=payload, method="POST")
    with urllib.request.urlopen(req, timeout=15) as resp:
        tok = json.loads(resp.read().decode("utf-8"))
    return tok["access_token"]


def _google_get(url: str, token: str) -> dict:
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def gmail_api_sync(con: sqlite3.Connection, oauth_path: Path, max_results: int = 25) -> dict:
    """Read-only Gmail REST sync using history.list with automatic HTTP 404 full-sync fallback."""
    if not oauth_path.is_file():
        return {"status": "skipped_no_credentials", "note": "Using OpenBot Gmail MCP; standalone OAuth file not present."}
    stamp = now_iso()
    try:
        token = _refresh_google_token(oauth_path)
        hist_id = get_state(con, "gmail_history_id", "")
        msg_ids: list[str] = []
        mode = "partial"
        if hist_id:
            try:
                url = f"https://gmail.googleapis.com/gmail/v1/users/me/history?startHistoryId={urllib.parse.quote(hist_id)}&historyTypes=messageAdded&maxResults={max_results}"
                res = _google_get(url, token)
                for h in res.get("history", []):
                    for added in h.get("messagesAdded", []):
                        mid = added.get("message", {}).get("id")
                        if mid:
                            msg_ids.append(mid)
                if res.get("historyId"):
                    set_state(con, "gmail_history_id", str(res["historyId"]), stamp)
            except urllib.error.HTTPError as err:
                if err.code != 404:
                    raise
                mode = "full_fallback_404"
                hist_id = ""
        if not hist_id:
            mode = "full" if mode != "full_fallback_404" else mode
            url = f"https://gmail.googleapis.com/gmail/v1/users/me/messages?maxResults={max_results}&includeSpamTrash=false"
            res = _google_get(url, token)
            msg_ids = [m["id"] for m in res.get("messages", []) if m.get("id")]
            prof = _google_get("https://gmail.googleapis.com/gmail/v1/users/me/profile", token)
            if prof.get("historyId"):
                set_state(con, "gmail_history_id", str(prof["historyId"]), stamp)

        ingested = 0
        for mid in dict.fromkeys(msg_ids):
            if con.execute("SELECT 1 FROM mail_ledger WHERE message_id=?", (mid,)).fetchone():
                continue
            meta_url = f"https://gmail.googleapis.com/gmail/v1/users/me/messages/{urllib.parse.quote(mid)}?format=metadata&metadataHeaders=From&metadataHeaders=Subject&metadataHeaders=Date"
            meta = _google_get(meta_url, token)
            hdrs = {h["name"].lower(): h["value"] for h in meta.get("payload", {}).get("headers", [])}
            labels = set(meta.get("labelIds", []))
            internal_ms = int(meta.get("internalDate", "0"))
            recv = datetime.fromtimestamp(internal_ms / 1000.0, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if internal_ms else stamp
            ingest_mail(
                con,
                message_id=mid,
                thread_id=meta.get("threadId", ""),
                received_at=recv,
                sender=hdrs.get("from", ""),
                subject=hdrs.get("subject", ""),
                category="general",
                priority="low",
                was_read=("UNREAD" not in labels),
                routed_to="iron",
                summary=meta.get("snippet", ""),
                now_str=stamp,
            )
            ingested += 1
        set_state(con, "gmail_last_ok_at", stamp, stamp)
        set_state(con, "gmail_last_error", "", stamp)
        return {"status": "ok", "mode": mode, "fetched": len(msg_ids), "ingested": ingested}
    except Exception as exc:
        set_state(con, "gmail_last_error", f"{type(exc).__name__}: {exc}"[:200], stamp)
        return {"status": "error", "error": f"{type(exc).__name__}: {exc}"}


def calendar_api_sync(con: sqlite3.Connection, oauth_path: Path, days: int = 14) -> dict:
    """Read-only Google Calendar REST sync (primary calendar)."""
    if not oauth_path.is_file():
        return {"status": "skipped_no_credentials", "note": "Standalone Google Calendar OAuth file not present."}
    stamp = now_iso()
    try:
        token = _refresh_google_token(oauth_path)
        t_min = stamp
        t_max = (parse_dt(stamp) + timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        url = (
            "https://www.googleapis.com/calendar/v3/calendars/primary/events?"
            + urllib.parse.urlencode({"singleEvents": "true", "orderBy": "startTime", "timeMin": t_min, "timeMax": t_max, "maxResults": 100})
        )
        res = _google_get(url, token)
        synced = 0
        for item in res.get("items", []):
            ev_id = item.get("id")
            start = item.get("start", {}).get("dateTime") or item.get("start", {}).get("date")
            end = item.get("end", {}).get("dateTime") or item.get("end", {}).get("date")
            if not (ev_id and start and end):
                continue
            upsert_calendar_event(
                con,
                event_id=ev_id,
                title=item.get("summary", "(Başlıksız)"),
                start_at=start,
                end_at=end,
                location=item.get("location", ""),
                source="google_calendar",
                status=item.get("status", "confirmed"),
                now_str=stamp,
            )
            synced += 1
        set_state(con, "calendar_last_ok_at", stamp, stamp)
        set_state(con, "calendar_last_error", "", stamp)
        return {"status": "ok", "synced": synced}
    except Exception as exc:
        set_state(con, "calendar_last_error", f"{type(exc).__name__}: {exc}"[:200], stamp)
        return {"status": "error", "error": f"{type(exc).__name__}: {exc}"}


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Central SQLite personal-ops store for OpenBot fleet.")
    p.add_argument("--db", type=Path, default=DEFAULT_DB, help="Path to personal-ops.db")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init")

    m = sub.add_parser("ingest-mail")
    m.add_argument("--message-id", required=True)
    m.add_argument("--thread-id", default="")
    m.add_argument("--received-at", required=True)
    m.add_argument("--sender", required=True)
    m.add_argument("--subject", required=True)
    m.add_argument("--category", choices=VALID_CATEGORIES, default="general")
    m.add_argument("--priority", choices=VALID_PRIORITIES, default="medium")
    m.add_argument("--was-read", type=int, choices=(0, 1), default=0)
    m.add_argument("--routed-to", choices=(*VALID_OWNERS, "none"), default="iron")
    m.add_argument("--summary", default="")
    m.add_argument("--due-at")
    m.add_argument("--create-task", action="store_true")
    m.add_argument("--task-status", choices=VALID_STATUSES, default="action_needed")
    m.add_argument("--now")

    tu = sub.add_parser("task-upsert")
    tu.add_argument("--title", required=True)
    tu.add_argument("--source", choices=VALID_SOURCES, default="iron")
    tu.add_argument("--source-ref")
    tu.add_argument("--owner", choices=VALID_OWNERS, default="iron")
    tu.add_argument("--priority", choices=VALID_PRIORITIES, default="medium")
    tu.add_argument("--category", choices=VALID_CATEGORIES, default="general")
    tu.add_argument("--status", choices=VALID_STATUSES, default="action_needed")
    tu.add_argument("--due-at")
    tu.add_argument("--summary", default="")
    tu.add_argument("--evidence", default="")
    tu.add_argument("--now")

    ts = sub.add_parser("task-status")
    ts.add_argument("--task-id", required=True)
    ts.add_argument("--status", choices=VALID_STATUSES, required=True)
    ts.add_argument("--evidence", default="")
    ts.add_argument("--now")

    tl = sub.add_parser("task-list")
    tl.add_argument("--owner", choices=VALID_OWNERS)
    tl.add_argument("--include-closed", action="store_true")

    mn = sub.add_parser("mark-mail-notified")
    mn.add_argument("--message-id", required=True)
    mn.add_argument("--now")

    cu = sub.add_parser("calendar-upsert")
    cu.add_argument("--event-id", required=True)
    cu.add_argument("--title", required=True)
    cu.add_argument("--start-at", required=True)
    cu.add_argument("--end-at", required=True)
    cu.add_argument("--location", default="")
    cu.add_argument("--source", default="google_calendar")
    cu.add_argument("--status", default="confirmed")
    cu.add_argument("--now")

    cc = sub.add_parser("calendar-conflicts")
    cc.add_argument("--hours", type=int, default=72)
    cc.add_argument("--now")

    su = sub.add_parser("sub-upsert")
    su.add_argument("--vendor", required=True)
    su.add_argument("--amount", type=float, required=True)
    su.add_argument("--currency", default="TRY")
    su.add_argument("--cadence", default="monthly")
    su.add_argument("--next-renewal-at")
    su.add_argument("--trial-ends-at")
    su.add_argument("--source-message-id")
    su.add_argument("--status", choices=("active", "trial", "cancelled"), default="active")
    su.add_argument("--now")

    dr = sub.add_parser("due-reminders")
    dr.add_argument("--mark-reminded", action="store_true")
    dr.add_argument("--now")

    br = sub.add_parser("brief")
    br.add_argument("--hours", type=int, default=48)
    br.add_argument("--now")

    sh = sub.add_parser("sync-health")
    sh.add_argument("--max-age-min", type=int, default=90)
    sh.add_argument("--now")

    ss = sub.add_parser("set-shadow")
    ss.add_argument("enabled", choices=("0", "1"))

    gs = sub.add_parser("google-sync")
    gs.add_argument("--oauth", type=Path, default=DEFAULT_OAUTH_FILE)
    gs.add_argument("--max-results", type=int, default=25)
    gs.add_argument("--calendar-days", type=int, default=14)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    readonly = args.cmd in ("task-list", "calendar-conflicts", "brief", "sync-health") and args.db.exists()
    with closing(connect(args.db, readonly=readonly)) as con:
        if args.cmd == "init":
            out = {"status": "ok", "db": str(args.db), "shadow_mode": get_state(con, "shadow_mode", "1")}
        elif args.cmd == "ingest-mail":
            with con:
                out = ingest_mail(
                    con,
                    message_id=args.message_id, thread_id=args.thread_id,
                    received_at=args.received_at, sender=args.sender,
                    subject=args.subject, category=args.category, priority=args.priority,
                    was_read=bool(args.was_read), routed_to=args.routed_to,
                    summary=args.summary, due_at=args.due_at,
                    create_task=args.create_task, task_status=args.task_status,
                    now_str=args.now,
                )
        elif args.cmd == "task-upsert":
            with con:
                out = upsert_task(
                    con,
                    title=args.title, source=args.source, source_ref=args.source_ref,
                    owner_agent=args.owner, priority=args.priority, category=args.category,
                    status=args.status, due_at=args.due_at, summary=args.summary,
                    evidence=args.evidence, now_str=args.now,
                )
        elif args.cmd == "task-status":
            with con:
                out = set_task_status(con, args.task_id, args.status, args.evidence, args.now)
        elif args.cmd == "task-list":
            q = "SELECT * FROM tasks WHERE 1=1"
            params: list[object] = []
            if not args.include_closed:
                q += " AND status NOT IN ('done', 'cancelled')"
            if args.owner:
                q += " AND owner_agent=?"
                params.append(args.owner)
            q += " ORDER BY CASE priority WHEN 'critical' THEN 0 WHEN 'high' THEN 1 WHEN 'medium' THEN 2 ELSE 3 END, COALESCE(due_at, '9999-12-31T00:00:00Z')"
            out = [dict(r) for r in con.execute(q, params)]
        elif args.cmd == "mark-mail-notified":
            stamp = now_iso(args.now)
            with con:
                con.execute(
                    "UPDATE mail_ledger SET notified_at=?, state=CASE WHEN state='analyzed' THEN 'notified' ELSE state END, updated_at=? WHERE message_id=?",
                    (stamp, stamp, args.message_id),
                )
            out = {"message_id": args.message_id, "notified_at": stamp}
        elif args.cmd == "calendar-upsert":
            with con:
                out = upsert_calendar_event(
                    con, event_id=args.event_id, title=args.title,
                    start_at=args.start_at, end_at=args.end_at,
                    location=args.location, source=args.source,
                    status=args.status, now_str=args.now,
                )
        elif args.cmd == "calendar-conflicts":
            out = find_calendar_conflicts(con, hours=args.hours, now_str=args.now)
        elif args.cmd == "sub-upsert":
            with con:
                out = upsert_subscription(
                    con, vendor=args.vendor, amount=args.amount, currency=args.currency,
                    cadence=args.cadence, next_renewal_at=args.next_renewal_at,
                    trial_ends_at=args.trial_ends_at, source_message_id=args.source_message_id,
                    status=args.status, now_str=args.now,
                )
        elif args.cmd == "due-reminders":
            with con:
                out = get_due_reminders(con, now_str=args.now, mark_reminded=args.mark_reminded)
        elif args.cmd == "brief":
            out = build_brief(con, hours=args.hours, now_str=args.now)
        elif args.cmd == "sync-health":
            out = sync_health(con, max_age_min=args.max_age_min, now_str=args.now)
            print(json.dumps(out, ensure_ascii=False, indent=2))
            return 2 if out["gmail_status"] in ("stale", "error") else 0
        elif args.cmd == "set-shadow":
            with con:
                set_state(con, "shadow_mode", args.enabled)
            out = {"shadow_mode": args.enabled == "1"}
        elif args.cmd == "google-sync":
            with con:
                out = {
                    "gmail": gmail_api_sync(con, args.oauth, args.max_results),
                    "calendar": calendar_api_sync(con, args.oauth, args.calendar_days),
                }
        else:
            return 1
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
