#!/usr/bin/env python3
"""Patch OpenBot Linux app.asar to raise Devin's ACP turnStallMs from 5m to 15m (9e5).

Linux Electron builds do not embed ASAR integrity hashes in the ELF binary, but each
file entry in the ASAR header carries SHA-256 full + 4 MiB block hashes. This tool
recomputes offsets, size, and SHA-256 block hashes for out/main/index.js, shifts all
subsequent file offsets, writes atomically, and verifies every file hash after write.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import sys
import tempfile

TARGET_PATH = ("out", "main", "index.js")
OLD_SNIPPET = b"devin: {\n\t\t...CUSTOM_ACP_FLAVOR,\n\t\tcompactsItself: true\n\t}"
NEW_SNIPPET = b"devin: {\n\t\t...CUSTOM_ACP_FLAVOR,\n\t\tcompactsItself: true,\n\t\tturnStallMs: 9e5\n\t}"
BLOCK_SIZE = 4 * 1024 * 1024


def read_asar_header(fh) -> tuple[dict, int]:
    prefix = fh.read(16)
    if len(prefix) != 16:
        raise ValueError("Truncated ASAR header")
    size_len, header_size, header_obj_size, json_size = struct.unpack("<IIII", prefix)
    if size_len != 4 or json_size == 0 or json_size > header_obj_size or header_obj_size > header_size:
        raise ValueError("Invalid ASAR Pickle header sizes")
    raw_json = fh.read(json_size)
    if len(raw_json) != json_size:
        raise ValueError("Truncated ASAR JSON header")
    header = json.loads(raw_json.decode("utf-8"))
    data_base = 8 + header_size
    return header, data_base


def encode_asar_header(header: dict) -> bytes:
    json_bytes = json.dumps(header, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    pad = (4 - (len(json_bytes) % 4)) % 4
    padded = json_bytes + (b"\x00" * pad)
    header_obj_size = 4 + len(padded)
    header_size = 4 + header_obj_size
    return struct.pack("<IIII", 4, header_size, header_obj_size, len(json_bytes)) + padded


def find_entry(header: dict, parts: tuple[str, ...]) -> dict:
    node = header
    for part in parts:
        files = node.get("files")
        if not isinstance(files, dict) or part not in files:
            raise KeyError("/".join(parts))
        node = files[part]
    if "offset" not in node or "size" not in node:
        raise ValueError(f"Target {'/'.join(parts)} is not a packed ASAR file")
    return node


def walk_packed_files(node: dict, prefix: str = ""):
    files = node.get("files")
    if not isinstance(files, dict):
        return
    for name, child in files.items():
        rel = f"{prefix}/{name}" if prefix else name
        if "files" in child:
            yield from walk_packed_files(child, rel)
        elif not child.get("unpacked") and "offset" in child and "size" in child:
            yield rel, child


def compute_integrity(data: bytes, block_size: int = BLOCK_SIZE) -> dict:
    blocks = [
        hashlib.sha256(data[i : i + block_size]).hexdigest()
        for i in range(0, len(data), block_size)
    ] or [hashlib.sha256(b"").hexdigest()]
    return {
        "algorithm": "SHA256",
        "hash": hashlib.sha256(data).hexdigest(),
        "blockSize": block_size,
        "blocks": blocks,
    }


def verify_asar(path: Path, check_all_hashes: bool = False) -> str:
    with path.open("rb") as fh:
        header, base = read_asar_header(fh)
        file_size = path.stat().st_size
        entry = find_entry(header, TARGET_PATH)
        offset = int(entry["offset"])
        size = int(entry["size"])
        fh.seek(base + offset)
        js = fh.read(size)
        if len(js) != size:
            raise ValueError("Truncated target entry in ASAR")
        if "integrity" in entry:
            bs = int(entry["integrity"].get("blockSize", BLOCK_SIZE))
            actual = compute_integrity(js, bs)
            if actual != entry["integrity"]:
                raise ValueError("Target entry integrity mismatch")
        if check_all_hashes:
            for rel, item in walk_packed_files(header):
                off = int(item["offset"])
                sz = int(item["size"])
                if base + off + sz > file_size:
                    raise ValueError(f"Entry out of bounds: {rel}")
                if "integrity" in item:
                    fh.seek(base + off)
                    blob = fh.read(sz)
                    bs = int(item["integrity"].get("blockSize", BLOCK_SIZE))
                    if compute_integrity(blob, bs) != item["integrity"]:
                        raise ValueError(f"Integrity mismatch: {rel}")
        if NEW_SNIPPET in js and OLD_SNIPPET not in js:
            return "patched"
        if js.count(OLD_SNIPPET) == 1 and NEW_SNIPPET not in js:
            return "unpatched"
        return "unknown"


def patch_asar(path: Path, backup: Path | None) -> str:
    state = verify_asar(path, check_all_hashes=False)
    if state == "patched":
        return "already-patched"
    if state != "unpatched":
        raise RuntimeError(f"Unexpected Devin flavor layout in {path} (refusing to patch)")

    with path.open("rb") as fh:
        header, old_base = read_asar_header(fh)
        entry = find_entry(header, TARGET_PATH)
        target_off = int(entry["offset"])
        target_old_size = int(entry["size"])
        fh.seek(old_base + target_off)
        old_js = fh.read(target_old_size)
        if old_js.count(OLD_SNIPPET) != 1:
            raise RuntimeError("Expected exactly one Devin flavor occurrence")
        new_js = old_js.replace(OLD_SNIPPET, NEW_SNIPPET, 1)
        delta = len(new_js) - target_old_size

        # Update target entry size/integrity and shift all files strictly after target_off
        entry["size"] = len(new_js)
        if "integrity" in entry:
            bs = int(entry["integrity"].get("blockSize", BLOCK_SIZE))
            entry["integrity"] = compute_integrity(new_js, bs)
        for _rel, item in walk_packed_files(header):
            if item is entry:
                continue
            off = int(item["offset"])
            if off > target_off:
                item["offset"] = str(off + delta)
            elif off == target_off:
                raise RuntimeError("Overlapping ASAR file offsets")

        new_header_bytes = encode_asar_header(header)
        st = path.stat()

        fd, tmp_name = tempfile.mkstemp(prefix=".app.asar.", dir=str(path.parent))
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as out:
                out.write(new_header_bytes)
                # Copy data region before target_off
                fh.seek(old_base)
                remaining = target_off
                while remaining > 0:
                    chunk = fh.read(min(1024 * 1024, remaining))
                    if not chunk:
                        raise IOError("Unexpected EOF before target entry")
                    out.write(chunk)
                    remaining -= len(chunk)
                # Write patched target entry
                out.write(new_js)
                # Copy data region after target_off + target_old_size
                fh.seek(old_base + target_off + target_old_size)
                while True:
                    chunk = fh.read(1024 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)
                out.flush()
                os.fsync(out.fileno())
            os.chmod(tmp_path, st.st_mode & 0o777)
            if verify_asar(tmp_path, check_all_hashes=False) != "patched":
                raise RuntimeError("Post-write ASAR verification failed")
            if backup is not None and not backup.exists():
                b_fd, b_tmp = tempfile.mkstemp(prefix=".app.asar.orig.", dir=str(backup.parent))
                os.close(b_fd)
                try:
                    shutil.copy2(path, b_tmp)
                    os.replace(b_tmp, backup)
                except Exception:
                    Path(b_tmp).unlink(missing_ok=True)
                    raise
            os.replace(tmp_path, path)
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise
    return "patched"


def revert_asar(path: Path, backup: Path) -> str:
    if not backup.is_file():
        raise FileNotFoundError(f"Backup not found: {backup}")
    if verify_asar(backup, check_all_hashes=False) not in ("unpatched", "patched"):
        raise RuntimeError(f"Backup failed ASAR integrity check: {backup}")
    fd, tmp_name = tempfile.mkstemp(prefix=".app.asar.revert.", dir=str(path.parent))
    os.close(fd)
    try:
        shutil.copy2(backup, tmp_name)
        os.replace(tmp_name, path)
    except Exception:
        Path(tmp_name).unlink(missing_ok=True)
        raise
    return "reverted"


def self_check() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        before_blob = b"HEAD_DATA" * 100
        js_blob = b"const X = {\n\t" + OLD_SNIPPET + b"\n};\n"
        after_blob = b"TAIL_DATA" * 200
        header = {
            "files": {
                "aaa.txt": {"size": len(before_blob), "offset": "0", "integrity": compute_integrity(before_blob)},
                "out": {
                    "files": {
                        "main": {
                            "files": {
                                "index.js": {
                                    "size": len(js_blob),
                                    "offset": str(len(before_blob)),
                                    "integrity": compute_integrity(js_blob),
                                }
                            }
                        }
                    }
                },
                "zzz.txt": {
                    "size": len(after_blob),
                    "offset": str(len(before_blob) + len(js_blob)),
                    "integrity": compute_integrity(after_blob),
                },
            }
        }
        asar = root / "app.asar"
        backup = root / "app.asar.orig"
        asar.write_bytes(encode_asar_header(header) + before_blob + js_blob + after_blob)
        orig_bytes = asar.read_bytes()
        assert verify_asar(asar, check_all_hashes=True) == "unpatched"
        assert patch_asar(asar, backup) == "patched"
        assert verify_asar(asar, check_all_hashes=True) == "patched"
        assert patch_asar(asar, backup) == "already-patched"
        assert revert_asar(asar, backup) == "reverted"
        assert asar.read_bytes() == orig_bytes
    print("[patch-openbot-asar] self-check OK")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--check", action="store_true")
    group.add_argument("--apply", action="store_true")
    group.add_argument("--revert", action="store_true")
    group.add_argument("--self-check", action="store_true")
    parser.add_argument("asar", nargs="?")
    parser.add_argument("--backup", default=None)
    parser.add_argument("--verify-all", action="store_true")
    args = parser.parse_args()

    if args.self_check:
        self_check()
        return 0
    if not args.asar:
        parser.error("asar path is required")
    asar = Path(args.asar)
    backup = Path(args.backup) if args.backup else asar.with_name(asar.name + ".orig")
    if args.check:
        state = verify_asar(asar, check_all_hashes=args.verify_all)
        print(state)
        return 0 if state == "patched" else 2 if state == "unpatched" else 3
    if args.apply:
        result = patch_asar(asar, backup)
        print(result)
        return 0
    if args.revert:
        result = revert_asar(asar, backup)
        print(result)
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
