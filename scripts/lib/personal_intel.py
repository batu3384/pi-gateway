"""Local policy and planning. No transport, agent invocation or writes to Personal Ops."""

from __future__ import annotations

from collections import defaultdict
from contextlib import closing
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import json
import math
from pathlib import Path
import re
import sqlite3
from statistics import median
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Istanbul")
PRIORITY_RANK = {"critical": 0, "high": 1, "medium": 2, "low": 3}
STATE = Path("/var/lib/pi-gateway/state.json")
SCHEMA = """
CREATE TABLE expectations(
 id TEXT PRIMARY KEY, owner TEXT NOT NULL, source TEXT NOT NULL, proof TEXT NOT NULL,
 deadline TEXT NOT NULL, grace INTEGER NOT NULL, version INTEGER NOT NULL, status TEXT NOT NULL,
 checked TEXT, result TEXT, receipt TEXT);
CREATE TABLE attention(id INTEGER PRIMARY KEY CHECK(id=1), mode TEXT, until_at TEXT);
CREATE TABLE notices(
 id TEXT PRIMARY KEY, priority TEXT, due TEXT, expires TEXT, status TEXT, receipt TEXT);
CREATE TABLE observations(
 id TEXT PRIMARY KEY, decision TEXT, reason TEXT, changed TEXT);
CREATE TABLE observer_state(id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER, last_tick TEXT);
INSERT INTO observer_state VALUES(1,0,NULL);
CREATE TABLE daily(day TEXT, decision TEXT, changes INTEGER, PRIMARY KEY(day,decision));
CREATE TABLE readiness(
 id TEXT NOT NULL, field TEXT NOT NULL, status TEXT, checked TEXT, PRIMARY KEY(id,field));
CREATE TABLE items(
 order_ref TEXT, item_ref TEXT, data TEXT NOT NULL, PRIMARY KEY(order_ref,item_ref));
CREATE TABLE sessions(
 id TEXT PRIMARY KEY, category TEXT, actual INTEGER, estimated INTEGER, deferred INTEGER, finished TEXT);
CREATE INDEX sessions_finished ON sessions(finished);
"""


def dt(value):
    d = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=TZ)


def utc(value):
    if isinstance(value, str):
        value = dt(value)
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def is_date_only(value):
    return isinstance(value, str) and bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", value.strip()))


def utc_end_of_day(value):
    if is_date_only(value):
        d = datetime.fromisoformat(value.strip()).replace(hour=23, minute=59, second=59, tzinfo=TZ)
        return utc(d)
    return utc(value)


def ref(value):
    if not isinstance(value, str) or not re.fullmatch(r"[\w.:-]{1,96}", value):
        raise ValueError("use a short opaque reference")
    return value


def integer(value, lo=0, hi=10080):
    if type(value) is not int or not lo <= value <= hi:
        raise ValueError("integer outside allowed range")
    return value


def expect(db, now, *, id, owner, source, proof, deadline, grace=60):
    if owner not in ("iron", "spider", "dijitaluni", "jarvis"):
        raise ValueError("unknown owner")
    if source not in ("gmail", "spider", "dijitaluni", "backup", "system", "manual"):
        raise ValueError("unknown source")
    if len(deadline) == 10:
        raise ValueError("explicit deadline time required")
    values = (owner, source, ref(proof), utc(deadline), integer(grace))
    old = db.execute("SELECT * FROM expectations WHERE id=?", (ref(id),)).fetchone()
    if old and old["owner"] != owner:
        raise ValueError("owner mismatch")
    if not old:
        db.execute("INSERT INTO expectations VALUES(?,?,?,?,?,?,1,'open',NULL,NULL,NULL)", (id, *values))
    elif tuple(old)[1:6] != values:
        if old["status"] != "open":
            raise ValueError("use a new id for a new expectation")
        db.execute(
            """UPDATE expectations SET owner=?,source=?,proof=?,deadline=?,grace=?,
                      version=version+1,checked=NULL,result=NULL,receipt=NULL WHERE id=?""",
            (*values, id),
        )
    return dict(db.execute("SELECT * FROM expectations WHERE id=?", (id,)).fetchone())


def evidence(db, now, *, id, owner, version, source, proof, result, receipt, checked, since=None):
    row = db.execute("SELECT * FROM expectations WHERE id=?", (ref(id),)).fetchone()
    if not row or (owner, source, proof, integer(version, 1, 10**9)) != (
        row["owner"],
        row["source"],
        row["proof"],
        row["version"],
    ):
        raise ValueError("stale or unrelated check")
    if result not in ("found", "cancelled", "absent", "failed", "partial"):
        raise ValueError("invalid evidence")
    if id.startswith("refund:") and result == "found":
        raise ValueError("confirm the cumulative amount on the purchase item")
    checked = utc(checked)
    if checked > now or (result not in ("found", "cancelled") and row["checked"] and row["checked"] > checked):
        raise ValueError("out of order")
    if row["status"] != "open":
        return {"status": row["status"]}
    # A generic successful sync cannot prove absence for this particular thread.
    if result == "absent" and (not since or utc(since) > row["deadline"] or utc(since) >= checked):
        raise ValueError("incomplete check interval")
    status = result if result in ("found", "cancelled") else "open"
    db.execute(
        "UPDATE expectations SET checked=?,result=?,status=?,receipt=? WHERE id=?",
        (checked, result, status, ref(receipt), id),
    )
    return {"status": status}


def expectations(db, now):
    out = []
    for row in db.execute("SELECT * FROM expectations WHERE status='open' ORDER BY deadline"):
        end = utc(dt(row["deadline"]) + timedelta(minutes=row["grace"]))
        checked = row["checked"]
        verdict = "pending"
        if now >= end:
            covered = (
                row["result"] == "absent"
                and end <= checked <= now
                and dt(now) - dt(checked) <= timedelta(hours=24)
            )
            if row["source"] == "gmail":
                sync = dict(db.execute("SELECT key,value FROM ops.sync_state WHERE key LIKE 'gmail_%'"))
                mode = sync.get("gmail_sync_mode", "mcp")
                success = sync.get(f"gmail_{mode}_success", "")
                covered = (
                    covered
                    and not sync.get("gmail_last_error")
                    and checked <= success <= now
                    and dt(now) - dt(success) <= timedelta(minutes=960 if mode == "mcp" else 90)
                    and not db.execute("SELECT 1 FROM ops.gmail_queue LIMIT 1").fetchone()
                    and not db.execute(
                        "SELECT 1 FROM ops.mail_ledger WHERE state='raw_synced' LIMIT 1"
                    ).fetchone()
                )
            verdict = "overdue" if covered else "unverified"
        out.append(
            {
                "id": row["id"],
                "owner": row["owner"],
                "proof": row["proof"],
                "version": row["version"],
                "source": row["source"],
                "verdict": verdict,
                "deadline": row["deadline"],
                "checked": checked,
            }
        )
    return out


def focus(db, now, *, mode, until=None):
    if mode not in ("focus", "class", "interview", "night", "normal"):
        raise ValueError("unknown mode")
    end = utc(until) if until and mode != "normal" else None
    if mode != "normal" and (not end or end <= now):
        raise ValueError("future expiry required")
    db.execute(
        """INSERT INTO attention VALUES(1,?,?) ON CONFLICT(id)
                  DO UPDATE SET mode=excluded.mode,until_at=excluded.until_at""",
        (mode, end),
    )
    return {"mode": mode, "until": end}


def notice(
    db,
    now,
    *,
    id,
    priority=None,
    due=None,
    expires=None,
    status="open",
    receipt=None,
    allow_downgrade=False,
):
    if (priority is not None and priority not in PRIORITY_RANK) or status not in (
        "open",
        "closed",
        "uncertain",
        "delivered",
    ):
        raise ValueError("invalid notice")
    if receipt is not None:
        ref(receipt)
    old = db.execute("SELECT * FROM notices WHERE id=?", (ref(id),)).fetchone()
    if old and (
        old["status"] in ("closed", "delivered") or (old["status"] == "uncertain" and status == "open")
    ):
        return dict(old)
    if old and old["receipt"] and receipt is not None and old["receipt"] != receipt:
        raise ValueError("receipt mismatch")
    final_receipt = receipt if receipt is not None else (old["receipt"] if old else None)
    if status in ("uncertain", "delivered"):
        ref(final_receipt)
    if old:
        if priority is None:
            final_priority = old["priority"]
        elif not allow_downgrade and PRIORITY_RANK[priority] > PRIORITY_RANK[old["priority"]]:
            final_priority = old["priority"]
        else:
            final_priority = priority
        final_due = utc(due) if due is not None else old["due"]
        final_expires = utc(expires) if expires is not None else old["expires"]
    else:
        final_priority = priority or "medium"
        final_due = utc(due) if due is not None else None
        final_expires = utc(expires) if expires is not None else None
    db.execute(
        """INSERT INTO notices VALUES(?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
                  priority=excluded.priority,due=excluded.due,expires=excluded.expires,
                  status=excluded.status,receipt=excluded.receipt""",
        (id, final_priority, final_due, final_expires, status, final_receipt),
    )
    return dict(db.execute("SELECT * FROM notices WHERE id=?", (id,)).fetchone())


def policy(mode, now, priority, due=None, expires=None):
    if expires and expires <= now:
        return "suppress", "expired"
    if priority == "critical" or (
        due and due <= max(mode["until_at"] or now, utc(dt(now) + timedelta(minutes=30)))
    ):
        return "immediate", "urgent"
    return ("defer", mode["mode"]) if mode["mode"] != "normal" else ("digest", "normal")


def network(now):
    try:
        age = dt(now).timestamp() - STATE.stat().st_mtime
        if 0 <= age <= 420:
            data = json.loads(STATE.read_text())
            if data.get("wan_probe_targets_total", 0) > 0:
                return data.get("internet_quality_status", "unknown")
    except (OSError, ValueError, AttributeError, TypeError):
        return "unknown"
    return "unknown"


def readiness(db, now, *, id, field, status):
    if field not in ("documents", "link", "equipment") or status not in ("verified", "missing"):
        raise ValueError("unknown readiness field")
    if id not in {item["id"] for item in preflight(db, now)}:
        raise ValueError("event cancelled, moved or outside window")
    db.execute(
        """INSERT INTO readiness VALUES(?,?,?,?) ON CONFLICT(id,field)
               DO UPDATE SET status=excluded.status,checked=excluded.checked""",
        (id, field, status, now),
    )
    return {"id": id, field: status}


def preflight(db, now):
    end = utc(dt(now) + timedelta(minutes=30))
    cards = {}
    for row in db.execute(
        """SELECT event_id,start_at,end_at,source FROM ops.calendar_events
                            WHERE status='confirmed' AND is_all_day=0 AND start_at>? AND start_at<=?""",
        (now, end),
    ):
        cards["cal:" + row["event_id"]] = (
            row["start_at"],
            row["end_at"],
            "dijitaluni" if row["source"] == "dijitaluni" else "iron",
        )
    task_cols = {r[1] for r in db.execute("PRAGMA ops.table_info(tasks)")}
    date_only_sql = "AND COALESCE(due_is_date_only, 0) = 0" if "due_is_date_only" in task_cols else ""
    for row in db.execute(
        f"""SELECT task_id,source_ref,due_at,category,source FROM ops.tasks
                            WHERE category IN ('interview','exam','academic') AND status NOT IN ('done','cancelled')
                            {date_only_sql} AND due_at>? AND due_at<=?""",
        (now, end),
    ):
        if len(row["due_at"]) <= 10:
            continue
        owner = "spider" if row["category"] == "interview" else "dijitaluni"
        if row["source"] == "calendar":
            cal_key = "cal:" + (row["source_ref"] or "")
            if cal_key not in cards or cards[cal_key][0] != row["due_at"]:
                continue
            cards[cal_key] = (row["due_at"], cards[cal_key][1], owner)
            continue
        cards["task:" + row["task_id"]] = (
            row["due_at"],
            utc(dt(row["due_at"]) + timedelta(minutes=60)),
            owner,
        )
    # Query full overlap horizon (including ongoing events and events starting after now+30m).
    max_end = max([finish for _, finish, _ in cards.values() if finish] + [end])
    intervals = {}
    for row in db.execute(
        """SELECT event_id,start_at,end_at FROM ops.calendar_events
           WHERE status!='cancelled' AND is_all_day=0 AND end_at>? AND start_at<?""",
        (now, max_end),
    ):
        intervals["cal:" + row["event_id"]] = (row["start_at"], row["end_at"])
    for key, (start, finish, _) in cards.items():
        intervals.setdefault(key, (start, finish or utc(dt(start) + timedelta(minutes=60))))
    result = []
    net = network(now) if cards else "unknown"
    for key, (start, finish, owner) in cards.items():
        # Do not persist calendar titles, URLs or meeting credentials.
        ident = hashlib.sha256(json.dumps([key, start]).encode()).hexdigest()[:32]
        card_end = finish or utc(dt(start) + timedelta(minutes=60))
        conflict_count = sum(
            1
            for other_key, (other_s, other_e) in intervals.items()
            if other_key != key and start < other_e and other_s < card_end
        )
        result.append(
            {
                "id": "prep:" + ident,
                "owner": owner,
                "start": start,
                "minutes": math.ceil((dt(start) - dt(now)).total_seconds() / 60),
                "network": net,
                "equipment": "unchecked",
                "documents": "unchecked",
                "link": "unchecked",
                "conflicts": conflict_count,
            }
        )
        for field, status in db.execute(
            "SELECT field,status FROM readiness WHERE id=? AND checked BETWEEN ? AND ?",
            ("prep:" + ident, utc(dt(now) - timedelta(minutes=30)), now),
        ):
            result[-1][field] = status
    return result


def observer(db, now, *, enabled):
    if type(enabled) is not bool:
        raise ValueError("enabled must be boolean")
    db.execute("UPDATE observer_state SET enabled=? WHERE id=1", (enabled,))
    return {"enabled": enabled, "observation_only": True}


def tick(db, now):
    if not db.execute("SELECT enabled FROM observer_state").fetchone()[0]:
        return {"enabled": False}
    report = overview(db, now, record=True)
    db.execute("UPDATE observer_state SET last_tick=? WHERE id=1", (now,))
    return {"enabled": True, "changes": len(report["changes"])}


def overview(db, now, record=False):
    mode = db.execute("SELECT mode,until_at FROM attention WHERE until_at>?", (now,)).fetchone()
    mode = dict(mode) if mode else {"mode": "normal", "until_at": None}
    events = expectations(db, now)
    cards = preflight(db, now)
    decisions = {}
    # Mirror eligible reminders for comparison, never consume or delay delivery slots.
    for task, priority, category, due, slot in db.execute(
        """
            SELECT task_id,priority,category,due_at,next_remind_at FROM ops.tasks
            WHERE status NOT IN ('done','cancelled') AND next_remind_at<=?""",
        (now,),
    ):
        key = hashlib.sha256(json.dumps([task, slot]).encode()).hexdigest()[:24]
        decisions["reminder:" + key] = policy(
            mode, now, "critical" if category == "security" else priority, due
        )
    for row in db.execute("SELECT * FROM notices WHERE status IN ('open','uncertain') ORDER BY id"):
        decisions["notice:" + row["id"]] = (
            ("reconcile", "uncertain")
            if row["status"] == "uncertain"
            else policy(mode, now, row["priority"], row["due"], row["expires"])
        )
    for item in events:
        if item["verdict"] == "overdue":
            decisions[f"missed:{item['id']}:{item['version']}"] = policy(mode, now, "medium")
    for item in purchases(db, now):
        for flag in item["flags"]:
            decisions[f"item:{item['key']}:{flag}"] = policy(mode, now, "medium", item.get(flag))
    for card in cards:
        decisions[card["id"]] = (
            "preflight",
            ":".join(
                [*(card[k] for k in ("network", "documents", "equipment", "link")), f"c={card['conflicts']}"]
            ),
        )
    changes = []
    if record:
        previous = {r["id"]: r for r in db.execute("SELECT * FROM observations WHERE decision!='inactive'")}
        for key in previous.keys() - decisions.keys():
            db.execute("UPDATE observations SET decision='inactive',changed=? WHERE id=?", (now, key))
        for key, (action, reason) in decisions.items():
            prior = previous.get(key)
            if prior and (prior["decision"], prior["reason"]) == (action, reason):
                continue
            if prior and action == "preflight" and next(c["minutes"] for c in cards if c["id"] == key) > 5:
                continue
            db.execute(
                """INSERT INTO observations VALUES(?,?,?,?) ON CONFLICT(id) DO UPDATE SET
                       decision=excluded.decision,reason=excluded.reason,changed=excluded.changed""",
                (key, action, reason, now),
            )
            db.execute(
                """INSERT INTO daily VALUES(?,?,1) ON CONFLICT(day,decision)
                       DO UPDATE SET changes=changes+1""",
                (dt(now).astimezone(TZ).date().isoformat(), action),
            )
            changes.append(key)
    state = dict(db.execute("SELECT enabled,last_tick FROM observer_state").fetchone())
    state["history"] = [
        dict(x) for x in db.execute("SELECT * FROM daily ORDER BY day DESC,decision LIMIT 35")
    ]
    return {
        "observation_only": True,
        "observer": state,
        "attention": mode,
        "expectations": events,
        "preflight": cards,
        "decisions": decisions,
        "changes": changes,
    }


def currency(value):
    if not re.fullmatch("[A-Z]{3}", value):
        raise ValueError("invalid currency")
    return value


def purchase(db, now, *, order, item, **fields):
    """Amounts are cumulative integer minor units, never inferred from seller notices."""
    key = (ref(order), ref(item))
    old = db.execute("SELECT data FROM items WHERE order_ref=? AND item_ref=?", key).fetchone()
    data = json.loads(old[0]) if old else {}
    immutable = {"vendor", "variant", "total", "currency"}
    event_dates = {"ordered", "delivered", "return_requested", "return_shipped", "return_received"}
    deadline_dates = {"delivery_due", "refund_due", "warranty_until"}
    dates = event_dates | deadline_dates
    if (
        fields.keys()
        - immutable
        - dates
        - {"invoice", "return_days", "seller_notice", "verified", "receipt", "price_watch", "quote"}
    ):
        raise ValueError("unsupported item field")
    if any(k in fields and fields[k] != data[k] for k in immutable if k in data):
        raise ValueError("item identity or total mismatch")
    old_verified = data.get("verified", 0)
    ledger = list(data.get("refund_receipts", []))
    if "receipt" in fields and "verified" not in fields:
        raise ValueError("receipt requires a new verified refund amount")
    if "verified" in fields:
        receipt_id = fields.get("receipt")
        if not receipt_id:
            raise ValueError("cumulative receipt required")
        ref(receipt_id)
        new_verified = integer(fields["verified"], 0, 10**12)
        if new_verified < old_verified:
            raise ValueError("cumulative receipt required")
        if new_verified == old_verified:
            if not ledger or ledger[-1]["receipt"] != receipt_id:
                raise ValueError("receipt mismatch for unchanged amount")
        else:
            if any(entry["receipt"] == receipt_id for entry in ledger):
                raise ValueError("duplicate refund receipt")
            ledger.append({"receipt": receipt_id, "cumulative": new_verified, "at": now})
    for field in event_dates & fields.keys():
        if field == "delivered":
            data["delivered_date_only"] = is_date_only(fields[field])
        fields[field] = utc(fields[field])
    for field in deadline_dates & fields.keys():
        fields[field] = utc_end_of_day(fields[field])
    data.update(fields)
    if ledger:
        data["refund_receipts"] = ledger
    for field in ("vendor", "variant", "invoice", "receipt"):
        if field in data:
            ref(data[field])
    ref(data["vendor"])
    currency(data["currency"])
    limit = integer(data["total"], 1, 10**12)
    verified = integer(data.get("verified", 0), 0, limit)
    integer(data.get("seller_notice", 0), 0, limit)
    if "return_days" in data:
        integer(data["return_days"], 0, 3650)
    timeline = [
        data[k]
        for k in ("ordered", "delivered", "return_requested", "return_shipped", "return_received")
        if k in data
    ]
    if timeline != sorted(timeline) or any(t > now for t in timeline):
        raise ValueError("invalid item chronology")
    if "quote" in fields:
        quote = fields["quote"]
        if (
            data.get("price_watch") is not True
            or not data.get("variant")
            or (quote["currency"], quote["variant"]) != (data["currency"], data["variant"])
        ):
            raise ValueError("incomparable quote")
        data["quote"] = {"total": integer(quote["total"], 1, 10**12), "at": now}
    data["key"] = hashlib.sha256(json.dumps(key).encode()).hexdigest()[:24]
    db.execute(
        """INSERT INTO items VALUES(?,?,?) ON CONFLICT(order_ref,item_ref)
                  DO UPDATE SET data=excluded.data""",
        (*key, json.dumps(data)),
    )
    full_refund = verified == limit
    for proof, due, received in (
        ("delivery", "delivery_due", data.get("delivered")),
        ("refund", "refund_due", full_refund),
    ):
        if due not in data:
            continue
        eid = proof + ":" + data["key"]
        if received:
            db.execute(
                """UPDATE expectations SET status='found',result='found',checked=?,receipt=?
                          WHERE id=? AND status='open'""",
                (now, data.get("receipt") or data["key"], eid),
            )
        elif proof == "delivery" and full_refund:
            db.execute(
                """UPDATE expectations SET status='cancelled',result='cancelled',checked=?,receipt=?
                          WHERE id=? AND status='open'""",
                (now, data.get("receipt") or data["key"], eid),
            )
        else:
            expect(db, now, id=eid, owner="iron", source="gmail", proof=proof, deadline=data[due], grace=1440)
    return item_status(data, now)


def item_status(data, now):
    flags = []
    verified = data.get("verified", 0)
    full = verified == data["total"]
    if verified and not full:
        flags.append("partial_refund")
    if data.get("seller_notice", 0) > verified:
        flags.append("unconfirmed_notice")
    if data.get("delivered") and "return_days" in data:
        end_dt = dt(data["delivered"]) + timedelta(days=data["return_days"])
        if data.get("delivered_date_only"):
            end_dt = end_dt.astimezone(TZ).replace(hour=23, minute=59, second=59)
        data["return_until"] = utc(end_dt)
    now_date = dt(now).astimezone(TZ).date()
    for field, days in (("return_until", 3), ("warranty_until", 30)):
        if not full and not data.get("return_requested") and field in data and now <= data[field]:
            days_left = (dt(data[field]).astimezone(TZ).date() - now_date).days
            if 0 <= days_left <= days:
                flags.append(field)
    quote = data.get("quote")
    if (
        not full
        and data.get("price_watch") is True
        and quote
        and quote["total"] < data["total"]
        and dt(now) - timedelta(days=1) <= dt(quote["at"]) <= dt(now)
    ):
        flags.append("price_drop")
        data["price_drop_minor"] = data["total"] - quote["total"]
    return {**data, "flags": flags, "fully_refunded": full, "remaining_minor": data["total"] - verified}


def purchases(db, now):
    return [
        {"order": order, "item": item, **item_status(json.loads(data), now)}
        for order, item, data in db.execute("SELECT * FROM items ORDER BY order_ref,item_ref")
    ]


def work(db, now, *, id, category, actual, finished, estimated=None, deferred=0):
    end = utc(finished)
    if end > now:
        raise ValueError("future work")
    if estimated is not None:
        integer(estimated, 1)
    row = (ref(id), ref(category), integer(actual, 1, 1440), estimated, integer(deferred), end)
    existing = db.execute("SELECT * FROM sessions WHERE id=?", (id,)).fetchone()
    if existing:
        if tuple(existing) != row:
            raise ValueError("conflicting session id")
        return {"recorded": id}
    end_dt = dt(end)
    start_dt = end_dt - timedelta(minutes=actual)
    target_day = end_dt.astimezone(TZ).date()
    day_total = 0
    window_lo = utc(end_dt - timedelta(hours=36))
    window_hi = utc(end_dt + timedelta(hours=36))
    for other in db.execute(
        "SELECT id,actual,finished FROM sessions WHERE finished BETWEEN ? AND ?", (window_lo, window_hi)
    ):
        other_end = dt(other["finished"])
        other_start = other_end - timedelta(minutes=other["actual"])
        if other_start < end_dt and start_dt < other_end:
            raise ValueError("overlapping work session")
        if other_end.astimezone(TZ).date() == target_day:
            day_total += other["actual"]
    if day_total + actual > 1440:
        raise ValueError("daily work exceeds 24 hours")
    db.execute("INSERT INTO sessions VALUES(?,?,?,?,?,?)", row)
    return {"recorded": id}


def capacity(db, now):
    rows = db.execute("SELECT * FROM sessions WHERE finished<=? ORDER BY finished,id", (now,)).fetchall()
    categories, ratios, days, deferred = (
        defaultdict(list),
        defaultdict(list),
        defaultdict(int),
        defaultdict(int),
    )
    seen, baseline, candidate = [], [], []
    for row in rows:
        cat, actual = row["category"], row["actual"]
        history = categories[cat]
        if len(seen) >= 5:
            simple = median(seen)
            baseline.append(abs(actual - simple))
            candidate.append(abs(actual - (median(history) if len(history) >= 3 else simple)))
        seen.append(actual)
        history.append(actual)
        if row["estimated"]:
            ratios[cat].append(actual / row["estimated"])
        deferred[cat] += row["deferred"]
        days[dt(row["finished"]).astimezone(TZ).date()] += actual
    span = (max(days) - min(days)).days if days else 0
    ready = len(rows) >= 10 and span >= 14 and len(days) >= 7
    by_type = ready and sum(candidate) < sum(baseline)
    return {
        "samples": len(rows),
        "span_days": span,
        "recorded_days": len(days),
        "model": ("category" if by_type else "median") if ready else "user_estimates",
        "daily_recorded_median": median(days.values()) if ready else None,
        "mae": [round(sum(v) / len(v), 2) if v else None for v in (baseline, candidate)],
        "categories": {
            cat: {
                "samples": len(values),
                "deferred": deferred[cat],
                "actual_estimate_ratio": round(median(ratios[cat]), 2) if ratios[cat] else None,
                "predicted_minutes": median(values if by_type else seen)
                if ready and len(values) >= 3
                else None,
            }
            for cat, values in categories.items()
        },
    }


def budget(db, changes, rates):
    factors = {
        "monthly": Decimal(1),
        "yearly": Decimal(1) / 12,
        "annual": Decimal(1) / 12,
        "weekly": Decimal(52) / 12,
        "quarterly": Decimal(1) / 3,
    }
    monthly, unknown = defaultdict(Decimal), 0
    for amount, code, cycle in db.execute(
        "SELECT amount,currency,cadence FROM ops.subscriptions WHERE status='active'"
    ):
        if cycle not in factors:
            unknown += 1
            continue
        monthly[currency(code)] += Decimal(str(amount)) * factors[cycle]
    before = {k: str(round(v, 2)) for k, v in monthly.items()}
    deltas = {}
    for code, delta in changes.items():
        value = Decimal(str(delta))
        if not value.is_finite() or abs(value) > 10**10 or monthly[currency(code)] + value < 0:
            raise ValueError("invalid monthly change")
        monthly[code] += value
        deltas[code] = str(round(value * 12, 2))
    combined = None
    if rates and not unknown and all(k == "TRY" or k in rates for k in monthly):
        fx = {k: Decimal(str(v)) for k, v in rates.items()}
        fx["TRY"] = Decimal(1)
        if not all(v.is_finite() and 0 < v < 10**8 for v in fx.values()):
            raise ValueError("invalid user rate")
        combined = str(round(sum((v * fx[k] for k, v in monthly.items()), Decimal(0)), 2))
    return {
        "before": before,
        "monthly": {k: str(round(v, 2)) for k, v in monthly.items()},
        "annual_delta": deltas,
        "unknown_cadence": unknown,
        "try_at_supplied_rates": combined,
    }


def simulate(
    db,
    now,
    *,
    added_minutes=0,
    block=90,
    rest=120,
    movable=0,
    fixed=None,
    monthly_changes=None,
    rates=None,
    categories=None,
):
    integer(block, 1, 960)
    integer(rest, 0, 960)
    integer(added_minutes)
    integer(movable)
    model = capacity(db, now)
    for category in categories or []:
        prediction = model["categories"].get(category, {}).get("predicted_minutes")
        if prediction is None:
            raise ValueError("provide explicit movable minutes instead")
        movable += math.ceil(prediction)
    start = dt(now).astimezone(TZ).replace(hour=0, minute=0, second=0, microsecond=0)
    window_end = start + timedelta(days=7)
    events = [
        (dt(s), dt(e))
        for s, e in db.execute(
            """SELECT start_at,end_at FROM ops.calendar_events
              WHERE status='confirmed' AND is_all_day=0 AND end_at>? AND start_at<?""",
            (now, utc(window_end)),
        )
    ]
    raw_extra = [(dt(event["start"]), dt(event["end"])) for event in fixed or []]
    if any(end <= begin for begin, end in raw_extra):
        raise ValueError("invalid fixed interval")
    now_dt = dt(now)
    extra = [(b, e) for b, e in raw_extra if e > now_dt and b < window_end]
    out_of_window = len(raw_extra) - len(extra)

    def schedule(busy):
        total = blocks = 0
        for index in range(7):
            day = start + timedelta(days=index)
            cursor = max(day + timedelta(hours=8), now_dt)
            end = day + timedelta(days=1)
            gaps = []
            for left, right in sorted(busy):
                if left >= end or right <= cursor:
                    continue
                gaps.append(max(0, int((left - cursor).total_seconds() // 60)))
                cursor = max(right, cursor)
            gaps.append(max(0, int((end - cursor).total_seconds() // 60)))
            available = max(0, sum(gaps) - rest)
            total += available
            blocks += min(available // block, sum(g // block for g in gaps))
        net_free = total - movable
        return {
            "free_minutes": net_free,
            "blocks": 0 if net_free <= 0 else min(blocks, net_free // block),
        }

    current, projected = schedule(events), schedule(events + extra)
    need = math.ceil(added_minutes / block)
    conflicts = sum(1 for i, (s, e) in enumerate(extra) for a, b in events + extra[:i] if s < b and e > a)
    verdict = (
        "conflict"
        if conflicts
        else "deficit"
        if projected["free_minutes"] < added_minutes or projected["free_minutes"] < 0
        else "fragmented"
        if projected["blocks"] < need
        else "fits_recorded_calendar"
    )
    return {
        "read_only": True,
        "calendar_count": len(events),
        "before": current,
        "projected": projected,
        "assumptions": {"rest_per_day": rest, "block": block, "movable": movable, "added": added_minutes},
        "blocks_required": need,
        "fixed_conflicts": conflicts,
        "out_of_window_fixed": out_of_window,
        "verdict": verdict,
        "remaining_minutes": projected["free_minutes"] - need * block,
        "budget": budget(db, monthly_changes or {}, rates or {}),
    }


def run(path, command, payload, now):
    path = Path(path).resolve()
    side = path.with_name("personal-intel.db")
    if (
        side.is_symlink()
        or not path.is_file()
        or side == path
        or (side.exists() and side.stat().st_nlink != 1)
    ):
        raise ValueError("invalid database")
    writes = {
        "expect": expect,
        "evidence": evidence,
        "focus": focus,
        "notice": notice,
        "readiness": readiness,
    }
    writes.update(purchase=purchase, work=work, observer=observer, tick=tick)
    reads = {
        "overview": overview,
        "expectations": expectations,
        "preflight": preflight,
        "purchases": purchases,
        "capacity": capacity,
        "simulate": simulate,
    }
    if command not in {*writes, *reads, "observe"}:
        raise ValueError("unknown operation")
    if not isinstance(payload, dict) or (command not in writes and command != "simulate" and payload):
        raise ValueError("invalid input")
    writable = command not in reads
    exists = side.exists()
    url = side.as_uri() + ("?mode=rwc" if writable else "?mode=ro")
    if not exists and not writable:
        url = ":memory:"
    with closing(sqlite3.connect(url, uri=True, timeout=1)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("ATTACH DATABASE ? AS ops", (path.as_uri() + "?mode=ro",))
        if not exists:
            db.executescript("BEGIN;\n" + SCHEMA + "\nCOMMIT;")
        if not writable:
            db.execute("PRAGMA query_only=ON")
        # A deferred transaction avoids acquiring a write lock on attached sources.
        db.execute("BEGIN")
        if command == "observe":
            return overview(db, now, record=True)
        if writable:
            return writes[command](db, now, **payload)
        return reads[command](db, now, **payload)
