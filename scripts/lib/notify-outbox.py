#!/usr/bin/env python3
"""Durable alert outbox for OpenBot Jarvis.

OpenBot's automation API starts an agent turn and its state lives on the SSD,
so an alert can fail long after it was "accepted".
Alerts are therefore queued on the SD card first and delivered at-least-once:

  enqueue  store an alert (stdin) and return immediately
  flush    send pending alerts (coalesced into one message), poll deliveries,
           retry failures with backoff, expire very old alerts
  status   print a JSON summary
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import sqlite3
import sys
import tempfile
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import uuid
from contextlib import closing
from pathlib import Path
from typing import Any

OUTBOX = Path(os.environ.get("NOTIFY_OUTBOX_DIR", "/var/lib/pi-gateway/notify/outbox"))
MAX_AGE_SEC = int(os.environ.get("NOTIFY_OUTBOX_MAX_AGE_SEC", "172800"))
DELIVERY_TIMEOUT_SEC = int(os.environ.get("NOTIFY_OUTBOX_DELIVERY_TIMEOUT_SEC", "1800"))
ITEM_LIMIT = 6000
MESSAGE_LIMIT = 11000
ROUTINE_NAME = "Heimdall olayları"
ROUTINE_TEXT_LIMIT = 1800  # Leaves room for the batch marker within OpenBot's 4,000 UTF-16 units.
FINAL_FAIL = {"failed", "cancelled", "interrupted"}
_BIDI_ZW = re.compile("[\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]")


def log(msg: str) -> None:
    print(f"[notify-outbox] {msg}", flush=True)


def sanitize(text: str) -> str:
    """Drop control, bidi and zero-width characters; keep newlines and tabs."""
    text = _BIDI_ZW.sub("", unicodedata.normalize("NFC", text))
    text = "".join(ch for ch in text if ch in "\n\t" or unicodedata.category(ch)[0] != "C")
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text[: ITEM_LIMIT - 1] + "…" if len(text) > ITEM_LIMIT else text


def _owner_ids() -> tuple[int, int] | None:
    try:
        st = OUTBOX.stat()
        return st.st_uid, st.st_gid
    except OSError:
        return None


def _write_json(path: Path, data: dict[str, Any]) -> None:
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp-")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False)
    os.chmod(tmp, 0o640)
    if os.geteuid() == 0 and (ids := _owner_ids()):
        os.chown(tmp, *ids)
    os.replace(tmp, path)


def _items(*, unreadable: list[Path] | None = None) -> list[tuple[Path, dict[str, Any]]]:
    out = []
    for path in sorted(OUTBOX.glob("*.json")):
        try:
            item = json.loads(path.read_text(encoding="utf-8"))
            if (not isinstance(item, dict) or item.get("state") not in ("pending", "sent")
                    or not isinstance(item.get("created"), (float, int))
                    or not all(isinstance(item.get(k), str) for k in ("id", "key", "text"))
                    or not isinstance(item.get("attempts"), int)):
                raise ValueError("invalid queue record")
            out.append((path, item))
        except (OSError, ValueError):
            if unreadable is not None:
                unreadable.append(path)
    return out


_SEQ = 0


def enqueue(key: str, text: str) -> str:
    global _SEQ
    OUTBOX.mkdir(parents=True, exist_ok=True)
    now = time.time()
    _SEQ += 1
    # Sortable ids keep queue order stable even for alerts queued within the same tick.
    item_id = f"{time.time_ns():020d}-{_SEQ:04d}-{uuid.uuid4().hex[:6]}"
    _write_json(OUTBOX / f"{item_id}.json", {
        "id": item_id, "key": key, "created": now, "text": sanitize(text),
        "state": "pending", "attempts": 0, "next_attempt": 0, "delivery_id": None, "sent_at": None,
    })
    return item_id


class Transport:
    """OpenBot local automation API (loopback only, token header file)."""

    def __init__(self, *, personal: bool = False, agent_name: str | None = None) -> None:
        self.personal = bool(personal or agent_name)
        state = os.environ.get("OPENBOT_STATE_DIR") or str(Path.home() / ".config/OpenBot")
        self.db_path = Path(state) / "openbot.db"
        auto = Path(state) / "automation"
        base = (auto / "url").read_text(encoding="utf-8").strip()
        if not re.fullmatch(r"http://127\.0\.0\.1:\d{1,5}", base):
            raise RuntimeError("automation url is not loopback")
        self.base = base
        self.headers = {}
        for line in (auto / "headers").read_text(encoding="utf-8").splitlines():
            if ":" in line:
                name, value = line.split(":", 1)
                self.headers[name.strip()] = value.strip()
        mode = "message" if self.personal else os.environ.get("OPENBOT_ALERT_MODE", "routine")
        if mode not in ("message", "routine"):
            raise RuntimeError("unknown OpenBot alert mode")
        self.routine_id = None
        target_agent = agent_name or ("Iron" if personal else None)
        configured = self._agent(None, target_agent)["id"] if target_agent else os.environ.get("JARVIS_AGENT_ID")
        if mode == "routine" or not configured:
            agent = self._agent(configured, os.environ.get("JARVIS_AGENT_NAME", "Jarvis"))
            configured = agent["id"]
            if mode == "routine":
                match = [r["id"] for r in agent.get("routines", [])
                         if r.get("name") == ROUTINE_NAME and r.get("active") is False]
                if len(match) != 1:
                    raise RuntimeError("paused Heimdall routine not found")
                self.routine_id = match[0]
        self.raw_agent_id = configured
        if self.routine_id:
            try:
                with self._open_db() as db:
                    placement = db.execute(
                        """SELECT run_in, active FROM projection_agent_routines
                           WHERE agent_id=? AND routine_id=?""", (configured, self.routine_id),
                    ).fetchone()
            except sqlite3.Error as exc:
                raise RuntimeError("cannot verify Heimdall routine placement") from exc
            if placement != ("thread", 0):
                raise RuntimeError("Heimdall routine is not paused in a separate thread")
        self.agent_id = urllib.parse.quote(configured, safe="")
        self.message_limit = ROUTINE_TEXT_LIMIT if self.routine_id else MESSAGE_LIMIT

    def _request(self, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        data = None if body is None else json.dumps(body, ensure_ascii=False).encode()
        headers = dict(self.headers, **({"Content-Type": "application/json"} if data else {}))
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=headers)
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read().decode() or "{}")

    def _agent(self, configured: str | None, name: str) -> dict:
        agents = self._request("GET", "/v1/agents")
        match = [a for a in agents if (a.get("id") == configured if configured else a.get("name") == name)]
        if len(match) != 1:
            raise RuntimeError(f"agent {name!r} not found")
        return match[0]

    def _open_db(self):
        return closing(sqlite3.connect(self.db_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5))

    def _routine_row(self, where: str, key: str) -> tuple | None:
        try:
            with self._open_db() as db:
                return db.execute(
                    f"""SELECT run_id, delivery_id, status FROM projection_routine_runs
                        WHERE agent_id=? AND routine_name=? AND run_source='script' AND {where}
                        ORDER BY created_at DESC LIMIT 1""", (self.raw_agent_id, ROUTINE_NAME, key),
                ).fetchone()
        except sqlite3.Error as exc:
            raise RuntimeError("OpenBot routine history unavailable") from exc

    def send(self, text: str, client_id: str) -> str:
        if self.routine_id:
            marker = f"[Pi Gateway batch: {client_id}]"
            # The routine endpoint has no idempotency key; reconcile its durable run before retrying.
            previous = self._routine_row("instr(instruction, ?) > 0", f"\n{marker}\n")
            if previous:
                return f"routine:{previous[0]}"
            rid = urllib.parse.quote(self.routine_id, safe="")
            result = self._request("POST", f"/v1/agents/{self.agent_id}/routines/{rid}/run",
                                   {"payload": f"{marker}\n{text}"})
            if not isinstance(result.get("runId"), str) or not result["runId"]:
                raise RuntimeError("no routine run id in receipt")
            return f"routine:{result['runId']}"
        receipt = self._request("POST", f"/v1/agents/{self.agent_id}/messages", {"text": text, "clientMessageId": client_id})
        deliveries = receipt.get("deliveries") or []
        if not deliveries or not deliveries[0].get("id"):
            raise RuntimeError("no delivery id in receipt")
        return deliveries[0]["id"]

    def status(self, delivery_id: str) -> str:
        row = None
        if delivery_id.startswith("routine:"):
            row = self._routine_row("run_id=?", delivery_id.removeprefix("routine:"))
            if row is None:
                return ""
            _, delivery_id, status = row
            if status != "succeeded":
                return status
            if not delivery_id:
                return ""
        result = self._request("GET", f"/v1/agents/{self.agent_id}/deliveries/{urllib.parse.quote(delivery_id, safe='')}")
        if (row is not None or self.personal) and result.get("status") == "completed":
            answer = str(result.get("answer") or "").strip()
            if not answer or answer.casefold() in {"[[no-update]]", "[silent]"}:
                return "failed"
        return str(result.get("status") or "")


def _backoff(attempts: int) -> int:
    return min(60 * 2 ** max(attempts - 1, 0), 1800)


def _compose(batch: list[dict[str, Any]], expired: int, limit: int = MESSAGE_LIMIT) -> tuple[str, int]:
    notice = "\n[Uzun olay metni kısaltıldı.]"
    def fit(text: str, space: int) -> str:
        return text if len(text) <= space else text[:space - len(notice)] + notice

    if len(batch) == 1 and not expired:
        return fit(batch[0]["text"], limit), 1
    oldest = time.strftime("%H:%M", time.localtime(batch[0]["created"]))
    def heading(count: int) -> str:
        text = f"Heimdall · uyarı (otomatik bildirim)\nKuyrukta biriken {count} bildirim (en eskisi {oldest})."
        if expired:
            text += f"\n\n{expired} eski bildirim saklama süresini aştığı için düşürüldü."
        return text + "\n\n"

    separator = "\n\n—\n\n"
    parts, size = [], 0
    for item in batch:
        chunk = item["text"]
        added = len(chunk) + (len(separator) if parts else 0)
        available = limit - len(heading(len(parts) + 1)) - size
        if added > available:
            if not parts:
                parts.append(fit(chunk, available))
            break
        parts.append(chunk)
        size += added
    return heading(len(parts)) + separator.join(parts), len(parts)


def flush() -> int:
    OUTBOX.mkdir(parents=True, exist_ok=True)
    with open(OUTBOX / ".lock", "w", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0
        now = time.time()
        items, expired, unreadable = [], 0, []
        for path, item in _items(unreadable=unreadable):
            if now - float(item.get("created", now)) > MAX_AGE_SEC:
                log(f"expired {item.get('key')} {item.get('id')}")
                path.unlink(missing_ok=True)
                expired += 1
            else:
                items.append((path, item))
        if unreadable:
            log(f"{len(unreadable)} unreadable records retained for inspection")
        if not items:
            return 0
        try:
            transport = Transport()
        except (OSError, RuntimeError, ValueError, urllib.error.URLError) as exc:
            log(f"OpenBot unavailable ({exc}); {len(items)} queued")
            return 0
        statuses = {}
        for path, item in items:
            if item["state"] != "sent":
                continue
            delivery_id = item["delivery_id"]
            if delivery_id not in statuses:
                try:
                    statuses[delivery_id] = transport.status(delivery_id)
                except urllib.error.HTTPError as exc:
                    statuses[delivery_id] = "lost" if exc.code == 404 else ""
                except (OSError, RuntimeError, ValueError, urllib.error.URLError):
                    statuses[delivery_id] = ""
            status = statuses[delivery_id]
            if status == "completed":
                path.unlink(missing_ok=True)
                item["state"] = "done"
            elif status in FINAL_FAIL or status == "lost" or now - float(item.get("sent_at") or now) > DELIVERY_TIMEOUT_SEC:
                log(f"delivery {status or 'timeout'} for {item['key']}; will retry")
                if status in FINAL_FAIL or status == "lost":
                    item["generation"] = item.get("generation", 0) + 1
                    item.pop("batch_id", None)
                item.update(state="pending", next_attempt=now + _backoff(item["attempts"]))
                _write_json(path, item)
        batch = [(p, i) for p, i in items if i["state"] == "pending" and float(i.get("next_attempt") or 0) <= now]
        if not batch:
            return 0
        retry_id = batch[0][1].get("batch_id")
        batch = [(p, i) for p, i in batch if i.get("batch_id") == retry_id]
        message, included = _compose([i for _, i in batch], expired, getattr(transport, "message_limit", MESSAGE_LIMIT))
        if not included:
            log("no eligible record fits the message limit")
            return 1
        batch = batch[:included]
        if retry_id is None:
            identity = "|".join(f"{i['id']}:{i.get('generation', 0)}" for _, i in batch)
            client_id = "outbox-" + hashlib.sha256(identity.encode()).hexdigest()
            # Bind delivery identity to its members before making the network request.
            for path, item in batch:
                item["batch_id"] = client_id
                _write_json(path, item)
        else:
            client_id = retry_id
        try:
            delivery_id = transport.send(message, client_id)
        except (OSError, RuntimeError, ValueError, urllib.error.URLError) as exc:
            log(f"send failed ({exc}); {len(batch)} kept for retry")
            for path, item in batch:
                item["attempts"] += 1
                item["next_attempt"] = now + _backoff(item["attempts"])
                _write_json(path, item)
            return 0
        for path, item in batch:
            item.update(state="sent", delivery_id=delivery_id, sent_at=now, attempts=item["attempts"] + 1)
            _write_json(path, item)
        log(f"sent {len(batch)} alert(s) as delivery {delivery_id}")
        return 0


def status() -> int:
    unreadable: list[Path] = []
    items = [i for _, i in _items(unreadable=unreadable)]
    print(json.dumps({
        "pending": sum(i["state"] == "pending" for i in items),
        "sent": sum(i["state"] == "sent" for i in items),
        "oldest_age_sec": int(time.time() - min((i["created"] for i in items), default=time.time())),
        "unreadable": len(unreadable),
    }))
    return 0


def self_check() -> int:
    global OUTBOX
    assert sanitize("a\x07b\u202ec\u200bd\n\n\n\ne") == "abcd\n\ne"
    assert len(sanitize("x" * 9000)) == ITEM_LIMIT
    with tempfile.TemporaryDirectory() as tmp:
        OUTBOX = Path(tmp)
        first = enqueue("k1", "Heimdall · uyarı\nbir")
        enqueue("k2", "Heimdall · uyarı\niki")
        items = [i for _, i in _items()]
        assert [i["key"] for i in items] == ["k1", "k2"] and items[0]["id"] == first
        msg, included = _compose(items, 1)
        assert included == 2
        assert "2 bildirim" in msg and "bir" in msg and "iki" in msg and "düşürüldü" in msg
        assert _compose(items[:1], 0) == (items[0]["text"], 1)
        os.environ["OPENBOT_STATE_DIR"] = str(Path(tmp) / "missing")
        assert flush() == 0 and len(_items()) == 2
    assert _backoff(1) == 60 and _backoff(10) == 1800
    print("[notify-outbox] self-check OK")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("command", choices=("enqueue", "flush", "status", "self-check"))
    ap.add_argument("--key", default="alert")
    args = ap.parse_args()
    if args.command == "enqueue":
        text = sys.stdin.read()
        if not text.strip():
            return 0
        print(enqueue(args.key, text))
        return 0
    return {"flush": flush, "status": status, "self-check": self_check}[args.command]()


if __name__ == "__main__":
    sys.exit(main())
