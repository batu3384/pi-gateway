#!/usr/bin/env python3
"""Smart error & log digest: replaces passive Dozzle browsing with deduplicated, redacted summaries.

Stdlib-only, zero continuous RAM daemon. Summarizes failed systemd units and recent error/warning
signatures from journald and running Docker containers for Glance and Jarvis ops reports.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import html
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from typing import Any

from gateway_observations import recent_summary

SECRET_PATTERNS = (
    re.compile(r"(?i)\b(?:bearer|basic)\s+\S+"),
    re.compile(r"""(?i)["']?(?:password|token|secret|api[_-]?key|cookie|authorization)["']?\s*[:=]\s*(?:"[^"]*"|'[^']*'|\S+)"""),
    re.compile(r"(?i)\b(bearer|token|password|parola|sifre|secret|api[_-]?key)\s*[:=]\s*\S+"),
    re.compile(r"(?i)([?&](?:token|code|key|sig|signature|auth|session)=)[^&\s]+"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),
    re.compile(r"\b[0-9a-f]{32,}\b", re.I),
)
NORM_PATTERNS = (
    (re.compile(r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?\b"), "<TS>"),
    (re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b"), "<IP>"),
    (re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I), "<UUID>"),
    (re.compile(r"\bpid=\d+\b|\[\d+\]"), "<PID>"),
    (re.compile(r"\b\d+\b"), "<N>"),
)
ERROR_LINE_RE = re.compile(r"(?i)\b(error|fatal|panic|oom-killer|killed process|traceback|exception|failed)\b")
WARN_LINE_RE = re.compile(r"(?i)\b(warn|warning|retry|timeout|throttl)\b")
SIGNATURE_LABELS = (
    (r"lookup dozzle\b", "Dozzle DNS çözümlemesi başarısız"),
    (r"lookup grafana\b", "Grafana DNS çözümlemesi başarısız"),
    (r"lookup |no such host|name resolution", "DNS çözümlemesi başarısız"),
    (r"out of memory|oom-killer|killed process", "Bellek baskısı veya süreç sonlandırma"),
    (r"database is locked|sqlite_busy", "SQLite kilit beklemesi"),
    (r"no space left|disk full", "Depolama alanı yetersiz"),
    (r"permission denied", "Erişim izni reddedildi"),
    (r"connection refused|connection reset|network is unreachable", "Ağ bağlantısı kurulamadı veya kesildi"),
    (r"timeout|timed out|deadline exceeded", "Zaman aşımı"),
    (r"certificate|tls handshake", "TLS bağlantısı veya sertifika hatası"),
    (r"adguard-rewrites-low", "AdGuard rewrite sayısı eksik"),
    (r"session expired|SessionTimeout", "Modem oturum zaman aşımı"),
    (r"Unknown key .* in section", "Systemd birim anahtarı uyarısı"),
    (r"marked world-inaccessible", "Systemd dosya izni uyarısı"),
    (r"HTTP/[23] skipped because it requires TLS", "Caddy TLS/HTTP protokol uyarısı"),
    (r"resetting rollup result cache", "VictoriaMetrics önbellek sıfırlama"),
    (r"not a global IP|Blocked address:", "Vaultwarden yerel IP ikon engeli"),
)
JOURNAL_TAG_RE = re.compile(r"^\S+\s+\S+\s+([A-Za-z0-9._@-]+)(?:\[\d+\])?:")


def _journal_source(line: str) -> str:
    m = JOURNAL_TAG_RE.match(line)
    return f"journald:{m.group(1)}" if m else "journald"


def category(line: str) -> str:
    return next((label for pattern, label in SIGNATURE_LABELS if re.search(pattern, line, re.I)), "Diğer")


def sanitize_line(raw: str, limit: int = 180) -> str:
    text = re.sub(r"[\x00-\x1f\x7f]+", " ", raw).strip()
    for pat in SECRET_PATTERNS:
        text = pat.sub("[REDACTED]", text)
    return text[:limit]


def signature_of(source: str, line: str) -> str:
    norm = line
    for pat, repl in NORM_PATTERNS:
        norm = pat.sub(repl, norm)
    return hashlib.sha256(f"{source}|{norm}".encode("utf-8")).hexdigest()[:12]


def _run_lines(cmd: list[str], timeout: int = 8) -> list[str] | None:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=timeout, check=False)
        return proc.stdout.splitlines() if proc.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def collect(
    *,
    out_path: Path,
    prom_path: Path,
    include_system: bool = True,
    sample_lines: list[tuple[str, str]] | None = None,
) -> dict[str, Any]:
    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    failed_units: list[str] = []
    buckets: dict[str, dict[str, Any]] = {}
    errors_24h = 0
    warnings_24h = 0
    unavailable = []

    def ingest(source: str, line: str, *, forced_level: str | None = None) -> None:
        nonlocal errors_24h, warnings_24h
        clean = sanitize_line(line, limit=2048)
        if not clean:
            return
        if forced_level == "error" or ERROR_LINE_RE.search(clean):
            level = "error"
            errors_24h += 1
        elif forced_level == "warn" or WARN_LINE_RE.search(clean):
            level = "warn"
            warnings_24h += 1
        else:
            return
        # Never persist or relay raw, potentially attacker-controlled log excerpts.
        label = category(clean)
        sig = signature_of(source, label if label != "Diğer" else clean[:180])
        entry = buckets.get(sig)
        if entry is None:
            buckets[sig] = {
                "sig": sig,
                "source": source,
                "level": level,
                "count": 1,
                "category": label,
            }
        else:
            entry["count"] += 1
            if level == "error":
                entry["level"] = "error"

    if sample_lines is not None:
        for src, ln in sample_lines:
            ingest(src, ln)
    elif include_system:
        units = _run_lines(["systemctl", "--failed", "--no-legend", "--plain"], timeout=5)
        if units is None:
            unavailable.append("systemd")
        for line in units or []:
            unit = line.split()[0] if line.split() else ""
            if unit.startswith(("pi-", "openbot")):
                failed_units.append(unit)
        journal = _run_lines(
            ["journalctl", "-p", "warning..emerg", "--since", "24 hours ago", "--no-pager", "-n", "400", "-o", "short-iso"],
            timeout=8,
        )
        if journal is None:
            unavailable.append("journald")
        for line in journal or []:
            if any(k in line.lower() for k in ("pi-gateway", "pi-fleet", "openbot", "oom", "ext4", "usb")):
                ingest(_journal_source(line), line, forced_level="warn")
        containers = _run_lines(["docker", "ps", "--format", "{{.Names}}"], timeout=5)
        if containers is None:
            unavailable.append("docker")
        for name in (containers or [])[:16]:
            try:
                proc = subprocess.run(
                    ["docker", "logs", name, "--since", "24h", "--tail", "250"],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    errors="replace",
                    timeout=5,
                    check=False,
                )
                if proc.returncode:
                    unavailable.append(f"docker:{name}")
                    continue
                for ln in proc.stdout.splitlines():
                    ingest(f"docker:{name}", ln)
            except (OSError, subprocess.SubprocessError):
                unavailable.append(f"docker:{name}")

    top = sorted(
        buckets.values(),
        key=lambda item: (0 if item["level"] == "error" else 1, -int(item["count"])),
    )[:10]

    payload = {
        "ts": now_iso,
        "failed_units": failed_units,
        "failed_units_count": -1 if "systemd" in unavailable else len(failed_units),
        "unavailable": unavailable,
        "errors_24h": errors_24h,
        "warnings_24h": warnings_24h,
        "unique_signatures": len(buckets),
        "top_signatures": top,
    }

    out_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{out_path.name}.", dir=str(out_path.parent))
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.replace(tmp, out_path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)

    prom = (
        "# HELP pi_gateway_log_errors_24h Error lines in bounded samples from the last 24h\n"
        "# TYPE pi_gateway_log_errors_24h gauge\n"
        f"pi_gateway_log_errors_24h {errors_24h}\n"
        "# HELP pi_gateway_log_warnings_24h Warning lines in bounded samples from the last 24h\n"
        "# TYPE pi_gateway_log_warnings_24h gauge\n"
        f"pi_gateway_log_warnings_24h {warnings_24h}\n"
        "# HELP pi_gateway_failed_units_count Currently failed pi-gateway/openbot systemd units\n"
        "# TYPE pi_gateway_failed_units_count gauge\n"
        f"pi_gateway_failed_units_count {payload['failed_units_count']}\n"
        "# TYPE pi_gateway_log_collection_incomplete gauge\n"
        f"pi_gateway_log_collection_incomplete {int(bool(unavailable))}\n"
    )
    prom_path.parent.mkdir(parents=True, exist_ok=True)
    fdp, tmpp = tempfile.mkstemp(prefix=f".{prom_path.name}.", dir=str(prom_path.parent))
    try:
        os.fchmod(fdp, 0o644)
        with os.fdopen(fdp, "w", encoding="utf-8") as fh:
            fh.write(prom)
        os.replace(tmpp, prom_path)
    finally:
        if os.path.exists(tmpp):
            os.unlink(tmpp)

    return payload


def format_report(digest_path: Path) -> str:
    if not digest_path.is_file():
        return "Hata özeti henüz toplanmadı."
    data = recent_summary(digest_path)
    if not data:
        return "Güncel hata özeti yok."
    lines = [
        "<b>Son 24 saatin günlük örneklemi</b>",
        f"Hatalar: <b>{data.get('errors_24h', 0)}</b> · Uyarılar: <b>{data.get('warnings_24h', 0)}</b> · Tekil imza: {data.get('unique_signatures', 0)}",
    ]
    if data.get("unavailable"):
        lines.append("Bazı günlük kaynakları okunamadı; sayılar eksik olabilir.")
    failed = data.get("failed_units") or []
    if failed:
        lines.append("Başarısız birimler: <code>" + html.escape(", ".join(failed)) + "</code>")
    merged: dict[tuple[str, str], dict[str, Any]] = {}
    for item in data.get("top_signatures") or []:
        label = item.get("category") or category(str(item.get("sample", "")))
        key = (str(item.get("source", "")), label)
        row = merged.get(key)
        if row is None:
            merged[key] = {"source": key[0], "category": label, "level": item.get("level", "warn"), "count": int(item.get("count", 0))}
        else:
            row["count"] += int(item.get("count", 0))
            if item.get("level") == "error":
                row["level"] = "error"
    ordered = sorted(merged.values(), key=lambda x: (0 if x["level"] == "error" else 1, -x["count"]))
    for item in ordered[:5]:
        lines.append("• " + html.escape(f"[{item['source']} ×{item['count']}] {item['category']}"))
    return "\n".join(lines)


def _self_check() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        out = root / "digest.json"
        prom = root / "digest.prom"
        data = collect(
            out_path=out,
            prom_path=prom,
            include_system=False,
            sample_lines=[
                ("docker:caddy", "2026-12-19T10:00:00Z ERROR token=secret123 failed on 192.0.2.10"),
                ("docker:caddy", "2026-12-19T10:05:00Z ERROR token=secret456 failed on 192.0.2.11"),
                ("journald", "WARN timeout retrying request"),
            ],
        )
        assert data["errors_24h"] == 2, data
        assert data["warnings_24h"] == 1, data
        assert data["unique_signatures"] == 2, data
        assert "secret123" not in out.read_text(encoding="utf-8")
        assert "sample" not in out.read_text(encoding="utf-8")
        assert "pi_gateway_log_errors_24h 2" in prom.read_text(encoding="utf-8")
    print("[log-digest] self-check OK")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Smart log & error digest")
    ap.add_argument("action", nargs="?", default="collect", choices=("collect", "report"))
    ap.add_argument("--self-check", action="store_true")
    ap.add_argument("--out", default="/var/lib/pi-gateway/log-digest.json")
    ap.add_argument("--prom", default="/var/lib/pi-gateway/metrics/pi_gateway_log_digest.prom")
    args = ap.parse_args(argv)
    if args.self_check:
        _self_check()
        return 0
    if args.action == "report":
        print(format_report(Path(args.out)))
        return 0
    collect(out_path=Path(args.out), prom_path=Path(args.prom))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
