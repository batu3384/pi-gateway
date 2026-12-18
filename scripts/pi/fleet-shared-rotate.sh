#!/usr/bin/env bash
# OpenBot fleet/shared/*.md rolling arşivleme (sıfır LLM, atomik).
# Dosya FLEET_SHARED_MAX_LINES satırı aşarsa üst başlığı korur, eski satırları archive/YYYY-MM/'e taşır.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REMOTE_DIR="${REMOTE_DIR:-/home/${USER:-pi}/pi-gateway}"

if [[ "${1:-}" == "--self-check" ]]; then
  tmp_root="$(mktemp -d)"
  trap 'rm -rf "$tmp_root"' EXIT
  mkdir -p "$tmp_root/shared"
  {
    echo "# tech_radar.md"
    echo ""
    echo "Yazıcı: Falcon"
    echo "Okur: Spider, Ultron, Iron"
    echo ""
    for i in $(seq 1 25); do
      echo "- 2026-11-21: Kayıt ${i}"
    done
  } >"$tmp_root/shared/tech_radar.md"
  FLEET_SHARED_MAX_LINES=10 OPENBOT_FLEET_ROOT="$tmp_root" bash "$0" >/dev/null
  live_lines="$(wc -l <"$tmp_root/shared/tech_radar.md" | tr -d ' ')"
  arch_count="$(find "$tmp_root/shared/archive" -name 'tech_radar.md' -type f | wc -l | tr -d ' ')"
  [[ "$live_lines" -le 16 && "$arch_count" -eq 1 ]] || {
    echo "[fleet-shared-rotate] self-check FAIL live=$live_lines arch=$arch_count" >&2
    exit 1
  }
  grep -q '^# tech_radar.md$' "$tmp_root/shared/tech_radar.md" || {
    echo "[fleet-shared-rotate] header kayboldu" >&2
    exit 1
  }
  echo "[fleet-shared-rotate] self-check OK"
  exit 0
fi

if [[ -f "${SCRIPT_DIR}/../lib/openbot-paths.sh" ]]; then
  # shellcheck source=../lib/openbot-paths.sh
  source "${SCRIPT_DIR}/../lib/openbot-paths.sh"
  FLEET="${OPENBOT_FLEET_ROOT:-$(openbot_data_root)/fleet}"
else
  FLEET="${OPENBOT_FLEET_ROOT:-/mnt/ssd/openbot-native/fleet}"
fi

SHARED_DIR="${FLEET}/shared"
MAX_LINES="${FLEET_SHARED_MAX_LINES:-120}"
[[ -d "$SHARED_DIR" ]] || exit 0

SHARED_DIR="$SHARED_DIR" FLEET_ROOT="$FLEET" MAX_LINES="$MAX_LINES" python3 - <<'PY'
import os
import stat
import tempfile
from datetime import datetime, timezone
from pathlib import Path

shared = Path(os.environ["SHARED_DIR"])
fleet_root = Path(os.environ["FLEET_ROOT"]).resolve()
data_root = fleet_root.parent
max_lines = max(10, int(os.environ.get("MAX_LINES", "120")))
month = datetime.now(timezone.utc).strftime("%Y-%m")
targets = (
    "system_health.md",
    "tech_radar.md",
    "english_log.md",
    "career_pipeline.md",
    "culture_library.md",
)


def split_header_body(lines: list[str]) -> tuple[list[str], list[str]]:
    # Header = initial title/metadata/table-header block before first data entry (##, -, or data table row)
    for idx, ln in enumerate(lines):
        s = ln.strip()
        if idx == 0:
            continue
        if s.startswith("## ") or s.startswith("- "):
            return lines[:idx], lines[idx:]
        if s.startswith("|---") or s.startswith("| ---"):
            return lines[: idx + 1], lines[idx + 1 :]
    return lines[:5], lines[5:]


def group_records(body: list[str]) -> list[list[str]]:
    """Group body lines into atomic logical records so a heading/entry is never split mid-record."""
    if not body:
        return []
    has_h2 = any(ln.lstrip().startswith("## ") for ln in body)
    records: list[list[str]] = []
    cur: list[str] = []
    for ln in body:
        s = ln.lstrip()
        starts_new = False
        if has_h2:
            starts_new = s.startswith("## ")
        elif s.startswith("- ") or s.startswith("* ") or s.startswith("|"):
            starts_new = True
        if starts_new and cur:
            records.append(cur)
            cur = [ln]
        else:
            cur.append(ln)
    if cur:
        records.append(cur)
    return records


def resolve_authoritative(entry: Path) -> Path | None:
    """Resolve authoritative regular file inside data_root without breaking symlinks."""
    if not entry.exists():
        return None
    target = entry.resolve() if entry.is_symlink() else entry
    try:
        target.resolve().relative_to(data_root)
    except ValueError:
        return None
    if target.is_symlink() or not target.is_file():
        return None
    if target.stat().st_nlink != 1:
        return None
    return target


def append_idempotent(arch_file: Path, overflow_text: str, mode: int) -> None:
    """Append overflow only if the exact block is not already at the tail of arch_file."""
    existing = ""
    if arch_file.exists():
        with open(arch_file, "rb") as rf:
            rf.seek(0, os.SEEK_END)
            size = rf.tell()
            chunk = min(size, len(overflow_text.encode("utf-8")) + 4096)
            rf.seek(size - chunk)
            existing = rf.read().decode("utf-8", errors="replace")
        if existing.endswith(overflow_text):
            return
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
    fd = os.open(arch_file, flags, mode)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as af:
            af.write(overflow_text)
            af.flush()
            os.fsync(af.fileno())
        os.chmod(arch_file, mode)
    except Exception:
        raise


rotated = 0
for name in targets:
    entry = shared / name
    p = resolve_authoritative(entry)
    if p is None:
        continue
    st_before = p.stat()
    src_mode = stat.S_IMODE(st_before.st_mode) & 0o666
    lines = p.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)
    header, body = split_header_body(lines)
    if len(body) <= max_lines:
        continue
    records = group_records(body)
    if len(records) <= 1:
        continue

    kept_records: list[list[str]] = []
    kept_len = 0
    for rec in reversed(records):
        if kept_records and kept_len + len(rec) > max_lines:
            break
        kept_records.append(rec)
        kept_len += len(rec)
    kept_records.reverse()
    cut = len(records) - len(kept_records)
    if cut <= 0:
        continue

    overflow = [ln for rec in records[:cut] for ln in rec]
    kept = header + [ln for rec in kept_records for ln in rec]

    # Optimistic concurrency check: skip safely if an agent modified the file mid-read.
    st_check = p.stat()
    if (st_check.st_mtime_ns, st_check.st_size, st_check.st_ino) != (
        st_before.st_mtime_ns,
        st_before.st_size,
        st_before.st_ino,
    ):
        print(f"[fleet-shared-rotate] SKIP {name}: concurrent write detected")
        continue

    arch_dir = shared / "archive" / month
    arch_dir.mkdir(parents=True, exist_ok=True)
    arch_file = arch_dir / name

    # Prepare new live file first, verify unchanged source, append archive idempotently, then atomic replace.
    fd, tmp_name = tempfile.mkstemp(prefix=f".{p.name}.", dir=str(p.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as tf:
            tf.writelines(kept)
            tf.flush()
            os.fsync(tf.fileno())
        os.chmod(tmp_name, src_mode)
        st_final = p.stat()
        if (st_final.st_mtime_ns, st_final.st_size, st_final.st_ino) != (
            st_before.st_mtime_ns,
            st_before.st_size,
            st_before.st_ino,
        ):
            os.unlink(tmp_name)
            print(f"[fleet-shared-rotate] SKIP {name}: concurrent write before replace")
            continue
        append_idempotent(arch_file, "".join(overflow), src_mode & 0o644)
        os.replace(tmp_name, p)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    rotated += 1
    print(f"[fleet-shared-rotate] {name}: archived={len(overflow)} kept={len(kept)}")

if rotated == 0:
    print("[fleet-shared-rotate] OK (rotasyon gerekmedi)")
PY

# Safe stale SSD TMPDIR cleanup:
# - Never rely on atime (SSD is mounted noatime).
# - Never touch active workspaces (.git dirs) or files currently held open by any process.
if [[ -z "${OPENBOT_FLEET_ROOT:-}" ]]; then
  _ob_tmp="${OPENBOT_TMP_DIR:-$(dirname "$FLEET")/tmp}"
  if [[ -d "$_ob_tmp" && ! -L "$_ob_tmp" ]]; then
    OB_TMP="$_ob_tmp" DRY_RUN="${FLEET_TMP_DRY_RUN:-false}" python3 - <<'PY'
import os
import time
from pathlib import Path

tmp_root = Path(os.environ["OB_TMP"]).resolve()
dry_run = os.environ.get("DRY_RUN", "false").lower() == "true"
cutoff = time.time() - 7 * 86400

# Collect open file paths from /proc/*/fd (best-effort on Linux) to protect active processes.
open_paths: set[str] = set()
proc = Path("/proc")
if proc.is_dir():
    for pid_dir in proc.iterdir():
        if not pid_dir.name.isdigit():
            continue
        fd_dir = pid_dir / "fd"
        try:
            for fd in fd_dir.iterdir():
                try:
                    target = os.readlink(fd)
                    if target.startswith(str(tmp_root)):
                        open_paths.add(target)
                except OSError:
                    pass
        except OSError:
            pass

# Skip top-level directories containing a .git repository (active agent workspace).
protected_dirs: set[Path] = set()
for child in tmp_root.iterdir():
    if child.is_dir() and not child.is_symlink():
        if (child / ".git").exists() or any(child.glob("*/.git")):
            protected_dirs.add(child.resolve())

removed_files = 0
removed_bytes = 0
for dirpath, dirnames, filenames in os.walk(tmp_root, topdown=True, followlinks=False):
    cur = Path(dirpath).resolve()
    if any(cur == pd or pd in cur.parents for pd in protected_dirs):
        dirnames[:] = []
        continue
    depth = len(cur.relative_to(tmp_root).parts)
    if depth >= 4:
        dirnames[:] = []
    for fname in filenames:
        fpath = cur / fname
        if fpath.is_symlink():
            continue
        if str(fpath) in open_paths:
            continue
        try:
            st = fpath.stat()
        except OSError:
            continue
        if st.st_mtime < cutoff:
            removed_files += 1
            removed_bytes += st.st_size
            if not dry_run:
                try:
                    fpath.unlink()
                except OSError:
                    pass

if not dry_run:
    for dirpath, _, _ in os.walk(tmp_root, topdown=False, followlinks=False):
        cur = Path(dirpath).resolve()
        if cur == tmp_root or any(cur == pd or pd in cur.parents for pd in protected_dirs):
            continue
        try:
            if not any(cur.iterdir()) and cur.stat().st_mtime < cutoff:
                cur.rmdir()
        except OSError:
            pass

if removed_files:
    action = "would remove" if dry_run else "removed"
    print(f"[fleet-shared-rotate] tmp cleanup: {action} {removed_files} stale files ({removed_bytes} bytes)")
PY
  fi
fi
