"""Read-only career analysis for Spider. Nothing here submits applications."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from contextlib import closing
from datetime import date, datetime
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
from statistics import median
import sys
from zipfile import ZipFile
from zoneinfo import ZoneInfo

SKILLS = (
    "python",
    "go",
    "golang",
    "java",
    "javascript",
    "typescript",
    "react",
    "docker",
    "kubernetes",
    "aws",
    "azure",
    "gcp",
    "linux",
    "sql",
    "postgresql",
    "git",
    "terraform",
    "ansible",
    "grafana",
    "prometheus",
    "redis",
    "fastapi",
    "bash",
    "c#",
    "c++",
    ".net",
    "node.js",
    "ci/cd",
)
EVENTS = {
    "goruntuleme": "view",
    "geri_cekildi": "withdrawal",
    "mulakat": "interview",
    "red": "rejection",
    "test_daveti": "test_invite",
    "mesaj": "message",
}
RESPONSES = {"interview", "rejection", "test_invite", "message"}


def normalized(value):
    return " ".join((value or "").casefold().replace("i\u0307", "i").split())


def profile_skills(names):
    if not isinstance(names, list) or any(not isinstance(n, str) or not n.strip() for n in names):
        raise ValueError("expected a list of skills")
    return {"go" if normalized(n) == "golang" else normalized(n) for n in names}


def mentions(text):
    text = normalized(text)
    return profile_skills([s for s in SKILLS if re.search(r"(?<!\w)" + re.escape(s) + r"(?!\w)", text)])


def cohort(db, today, *, days=30, group="platform"):
    if (
        type(days) is not int
        or not 1 <= days <= 365
        or group not in ("platform", "cv", "role", "month", "version")
    ):
        raise ValueError("invalid cohort")
    history = defaultdict(list)
    for row in db.execute("""SELECT platform,ilan_id,olay_turu,date(olay_zamani),zaman_bilinmiyor
                             FROM basvuru_olay WHERE olay_turu!='basvuru'"""):
        platform, job, kind, when, unknown = row
        if kind in EVENTS:
            history[platform, job].append(
                (EVENTS[kind], None if unknown or not when else date.fromisoformat(when))
            )
    counts, delays = defaultdict(Counter), defaultdict(list)
    missing = recent = total = 0
    for platform, job, applied, axis, cv, title in db.execute("""
            SELECT b.platform,b.ilan_id,date(b.tarih),b.cv_eksen,b.cv_dosya,i.baslik
            FROM basvuru b LEFT JOIN ilan i USING(platform,ilan_id)"""):
        total += 1
        if not applied or date.fromisoformat(applied) > today:
            missing += 1
            continue
        start = date.fromisoformat(applied)
        if (today - start).days < days:
            recent += 1
            continue
        label = {
            "platform": platform,
            "cv": axis,
            "month": applied[:7],
            "role": normalized(title),
            "version": hashlib.sha256(cv.encode()).hexdigest()[:12] if cv else None,
        }[group] or "unknown"
        metrics = counts[label]
        metrics["applications"] += 1
        events = history[platform, job]
        within = [(k, (d - start).days) for k, d in events if d and 0 <= (d - start).days < days]
        metrics.update({k for k, _ in within})
        if any(not d or d < start for _, d in events):
            metrics["incomplete_dates"] += 1
        if any(k in RESPONSES and not d for k, d in events):
            metrics["undated_responses"] += 1
        replies = [lag for k, lag in within if k in RESPONSES]
        if replies:
            metrics["observed_responses"] += 1
            delays[label].append(min(replies))
        else:
            metrics["no_dated_response"] += 1
    groups = {}
    for label, metrics in sorted(counts.items()):
        n = metrics["applications"]
        groups[label] = {
            **metrics,
            "small_sample": n < 20,
            "observed_responses": metrics["observed_responses"],
            "response_pct": round(100 * metrics["observed_responses"] / n, 2),
            "interview_pct": round(100 * metrics["interview"] / n, 2),
            "median_first_response_days": median(delays[label]) if delays[label] else None,
        }
    return {
        "total": total,
        "immature": recent,
        "invalid_date": missing,
        "window_days": days,
        "group": group,
        "groups": groups,
    }


def skills(db, today, *, known=None, reviewed=None, hours=None):
    have = profile_skills(known or [])
    freq, must, optional, unlock = Counter(), Counter(), Counter(), Counter()
    active, fingerprints = set(), set()
    insufficient = 0
    for platform, job, title, company, text in db.execute(
        "SELECT platform,ilan_id,baslik,sirket,ozet FROM ilan WHERE ilan_aktif=1"
    ):
        active.add((platform, str(job)))
        if not text or len(text.strip()) < 80 or not title or not company:
            insufficient += 1
            continue
        fingerprint = tuple(map(normalized, (title, company, text)))
        if fingerprint not in fingerprints:
            fingerprints.add(fingerprint)
            freq.update(mentions(text))
    # A human/Spider-reviewed cross-platform id and all non-skill conditions are required for eligibility.
    postings = {}
    seen_jobs = {}
    for item in reviewed or []:
        key = item["canonical_id"]
        job_key = (item["platform"], str(item["job"]))
        if not key or job_key not in active:
            raise ValueError("unverified posting")
        if job_key in seen_jobs and seen_jobs[job_key] != key:
            raise ValueError("same posting mapped to multiple canonical ids")
        seen_jobs[job_key] = key
        requirement = (
            profile_skills(item["required"]),
            profile_skills(item.get("preferred", [])),
            item["other_conditions_met"] is True,
        )
        if key in postings and postings[key] != requirement:
            raise ValueError("conflicting duplicate requirements")
        postings[key] = requirement
    for required, preferred, eligible in postings.values():
        must.update(required)
        optional.update(preferred - required)
        missing = required - have
        if known is not None and eligible and len(missing) == 1:
            unlock.update(missing)
    opportunity = []
    for skill, count in unlock.most_common():
        cost = (hours or {}).get(skill)
        if cost is not None and (type(cost) not in (int, float) or not 0 < cost <= 10000):
            raise ValueError("invalid training hours")
        opportunity.append(
            {
                "skill": skill,
                "additional_postings": count,
                "estimated_hours": cost,
                "per_hour": round(count / cost, 3) if cost else None,
            }
        )
    return {
        "active": len(active),
        "insufficient_text": insufficient,
        "unique_summaries": len(fingerprints),
        "mentions_only": freq,
        "profile_provided": known is not None,
        "reviewed": len(postings),
        "required": must,
        "preferred": optional,
        "opportunities": opportunity,
    }


def documents(root, today, *, required, selected, max_bytes, package=None):
    if not root.is_absolute() or root.is_symlink() or not root.is_dir():
        raise ValueError("operator-selected directory required")
    if not required or not isinstance(required, dict) or not isinstance(selected, dict):
        raise ValueError("required and selected must be mappings")
    if type(max_bytes) is not int or not 1 <= max_bytes <= 20 * 1024**2:
        raise ValueError("invalid size limit")
    if selected.keys() - required.keys():
        raise ValueError("unexpected attachment")
    issues, versions, names, kinds = {}, {}, set(), set()
    total = 0
    output = BytesIO()
    with ZipFile(output, "w") as archive:
        for kind, expected in required.items():
            if not re.fullmatch(r"[\w-]{1,48}", kind) or kind.casefold() in kinds:
                raise ValueError("invalid or duplicate document type")
            kinds.add(kind.casefold())
            if kind not in selected:
                issues[kind] = "missing"
                continue
            entry = selected[kind]
            name = entry["name"]
            if not re.fullmatch(r"[\w -][\w .-]{0,110}\.pdf", name, re.I) or name.casefold() in names:
                raise ValueError("invalid or repeated PDF name")
            names.add(name.casefold())
            if entry.get("expires") and date.fromisoformat(entry["expires"]) < today:
                issues[kind] = "expired"
                continue
            try:
                fd = os.open(root / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            except FileNotFoundError:
                issues[kind] = "missing"
                continue
            with os.fdopen(fd, "rb") as file:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise ValueError("regular unlinked copy required")
                data = file.read(max_bytes - total + 1)
            if total + len(data) > max_bytes:
                issues[kind] = "too_large"
                continue
            if not data.startswith(b"%PDF-") or b"%%EOF" not in data[-1024:]:
                issues[kind] = "invalid_pdf_envelope"
                continue
            versions[kind] = hashlib.sha256(data).hexdigest()
            if expected and expected != versions[kind]:
                issues[kind] = "version_mismatch"
                continue
            total += len(data)
            if package:
                archive.writestr(kind + ".pdf", data)
    if package and not issues:
        if not re.fullmatch(r"[\w-]{1,60}\.zip", package):
            raise ValueError("invalid package name")
        if output.tell() > max_bytes:
            issues["package"] = "too_large"
        else:
            with (root / package).open("xb") as dest:
                dest.write(output.getbuffer())
    return {"issues": issues, "bytes": total, "versions": versions, "packed": bool(package and not issues)}


def rehearsal(db, today, *, platform, job, english=False, answer=None, project=None):
    row = db.execute(
        """SELECT i.baslik,i.ozet,b.cv_dosya FROM ilan i
                        LEFT JOIN basvuru b USING(platform,ilan_id)
                        WHERE i.platform=? AND i.ilan_id=?""",
        (platform, job),
    ).fetchone()
    if not row:
        raise ValueError("unknown posting")
    title, text, cv = row
    source = {"platform": platform, "job": job}
    questions = [
        {
            "source": source,
            "type": "hr",
            "question": f"Why are you interested in the {title} position?"
            if english
            else f"{title} pozisyonu neden ilgini çekti?",
        }
    ]
    for skill in sorted(mentions(text))[:4]:
        questions.append(
            {
                "source": source,
                "type": "technical",
                "question": f"How would you diagnose a failure involving {skill}?"
                if english
                else f"{skill} kullanılan bir sistemde hatayı nasıl teşhis edersin?",
            }
        )
    if project:
        if not re.fullmatch(r"[\w .-]{1,64}", project):
            raise ValueError("invalid project label")
        questions.append(
            {
                "source": "selected_project",
                "type": "project",
                "question": f"What trade-off did you make in {project}?"
                if english
                else f"{project} projesinde hangi alternatifleri neden eledin?",
            }
        )
    feedback = None
    if answer:
        evidence = bool(re.search(r"\d|measur|ölç|test", normalized(answer)))
        feedback = {
            "technical": "needs_specialist_review",
            "delivery": "has_evidence_cue" if evidence else "add_evidence",
            "language": "cipher_review" if english else "not_assessed",
            "follow_up": (
                ("How did you validate that result?" if evidence else "How would you measure success?")
                if english
                else ("Sonucu nasıl doğruladın?" if evidence else "Başarıyı nasıl ölçerdin?")
            ),
        }
    return {
        "questions": questions,
        "feedback": feedback,
        "cv_reference": hashlib.sha256(cv.encode()).hexdigest()[:12] if cv else None,
        "cv_content": "not_read",
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("operation", choices=("cohort", "skills", "rehearsal", "documents"))
    p.add_argument("--stdin", action="store_true")
    args = p.parse_args()
    root = Path(os.environ.get("OPENBOT_DATA_ROOT", "/mnt/ssd/openbot-native"))
    path = root / "fleet/spider/basvurular/spider.db"
    today = datetime.now(ZoneInfo("Europe/Istanbul")).date()
    try:
        data = json.load(sys.stdin) if args.stdin else {}
        if args.operation == "documents":
            result = documents(Path(os.environ["PI_DOCUMENT_ROOT"]), today, **data)
            print(json.dumps(result, ensure_ascii=False))
            return
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=3)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("BEGIN")
            result = {"cohort": cohort, "skills": skills, "rehearsal": rehearsal}[args.operation](
                db, today, **data
            )
        print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    except (OSError, ValueError, KeyError, TypeError, AttributeError, sqlite3.Error) as exc:
        raise SystemExit(f"Career operation unavailable: {type(exc).__name__}") from None


if __name__ == "__main__":
    os.umask(0o077)
    main()
