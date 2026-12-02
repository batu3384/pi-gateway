"""Staged Caddy releases for a directory bind mount, not a live installer.

The caller supplies validation, reload and TLS verification for one fixed
Caddy instance. Mount the parent directory, never the active link or one file.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import tempfile
from pathlib import Path
from uuid import uuid4

RELEASE = re.compile(r"releases/[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", re.ASCII)
DOMAIN = re.compile(r"[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?", re.ASCII)
LOCAL_BLOCKS = ("DIRECT IP PANELS", "LAN IP PANEL", "TAILSCALE PANEL")
CONTAINER_ROOT = "/etc/caddy/tls-releases"


class TransactionError(RuntimeError):
    pass


def prepare_release(root: Path, name: str, domain: str, config: str, previous_config: str,
                    certificate: bytes, key: bytes) -> Path:
    """Build a private candidate without changing the active link or legacy files."""
    pointer = f"releases/{name}"
    if not RELEASE.fullmatch(pointer) or not DOMAIN.fullmatch(domain) or ".." in domain:
        raise TransactionError("Invalid candidate name or domain")
    if root.is_symlink() or not root.is_dir() or root.stat().st_mode & 0o077:
        raise TransactionError("Staging root must be an existing private directory")
    lines = previous_config.splitlines()
    for label in LOCAL_BLOCKS:
        begin, end = f"# BEGIN {label}", f"# END {label}"
        def matches(line: str, marker: str) -> bool:
            return line == marker or (label == "TAILSCALE PANEL" and line.startswith(marker + " "))
        if any(matches(line, begin) or matches(line, end) for line in config.splitlines()):
            raise TransactionError("Candidate must not supply Pi-local blocks")
        starts = [index for index, line in enumerate(lines) if matches(line, begin)]
        stops = [index for index, line in enumerate(lines) if matches(line, end)]
        if starts or stops:
            if len(starts) != 1 or len(stops) != 1 or starts[0] >= stops[0]:
                raise TransactionError("Incomplete or duplicate Pi-local block")
            if lines[starts[0]][len(begin):] != lines[stops[0]][len(end):]:
                raise TransactionError("Mismatched Pi-local markers")
            block = lines[starts[0] + 1:stops[0]]
            if any(line.startswith(("# BEGIN ", "# END ")) for line in block):
                raise TransactionError("Overlapping Pi-local blocks")
            config = config.rstrip() + "\n\n" + "\n".join(lines[starts[0]:stops[0] + 1]) + "\n"
    cert_name, key_name = f"{domain}.pem", f"{domain}-key.pem"
    tls_line = f"tls /etc/caddy/certs/{cert_name} /etc/caddy/certs/{key_name}"
    compiled = []
    certificates = 0
    for line in config.splitlines():
        if re.match(r"^[ \t]*tls(?:\s|$)", line):
            if line.strip() != tls_line:
                raise TransactionError("Unexpected TLS source in candidate")
            line = line.replace("/etc/caddy/certs/", f"{CONTAINER_ROOT}/{pointer}/")
            certificates += 1
        compiled.append(line)
    if not certificates or not certificate or not key:
        raise TransactionError("Candidate must include its TLS pair")
    releases = root / "releases"
    releases.mkdir(mode=0o700, exist_ok=True)
    if releases.is_symlink():
        raise TransactionError("Release directory must not be a symlink")
    candidate = root / pointer
    if candidate.exists() or candidate.is_symlink():
        raise TransactionError("Release already exists")
    with tempfile.TemporaryDirectory(prefix=".pending-", dir=releases) as folder:
        staging = Path(folder) / "candidate"
        staging.mkdir(mode=0o700)
        for file, content in (("Caddyfile", ("\n".join(compiled) + "\n").encode()),
                              (cert_name, certificate), (key_name, key)):
            with os.fdopen(os.open(staging / file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
        sync_directory(staging)
        os.rename(staging, candidate)
        sync_directory(releases)
    return candidate


def sync_directory(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def replace(path: Path, write) -> None:
    temp = path.with_name(f".{path.name}.{uuid4().hex}")
    try:
        write(temp)
        os.replace(temp, path)
        sync_directory(path.parent)
    finally:
        temp.unlink(missing_ok=True)


class CaddyTLS:
    def __init__(self, root: Path, validate, reload, verify):
        self.root = root
        self.validate = validate
        self.reload = reload
        self.verify = verify

    def release(self, pointer: str) -> Path:
        if not RELEASE.fullmatch(pointer):
            raise TransactionError("Invalid release reference")
        path = self.root / pointer
        if path.parent.is_symlink() or path.is_symlink() or not path.is_dir():
            raise TransactionError("Release is missing or not a directory")
        config = path / "Caddyfile"
        if config.is_symlink() or not config.is_file():
            raise TransactionError("Release Caddyfile is missing")
        return path

    def set_active(self, pointer: str) -> None:
        self.release(pointer)
        replace(self.root / "active", lambda temp: temp.symlink_to(pointer))

    @property
    def journal(self) -> Path:
        return self.root / "pending.json"

    def clear(self) -> None:
        self.journal.unlink()
        sync_directory(self.root)

    def save_pending(self, previous: str, candidate: str) -> None:
        def write(temp: Path) -> None:
            with os.fdopen(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as stream:
                json.dump({"previous": previous, "candidate": candidate}, stream)
                stream.flush()
                os.fsync(stream.fileno())
        replace(self.journal, write)

    def restore(self, previous: str, candidate: str) -> None:
        active = os.readlink(self.root / "active")
        if active not in (previous, candidate):
            raise TransactionError("Active release changed outside the transaction")
        self.set_active(previous)
        self.reload(self.root / "active" / "Caddyfile")
        self.verify(self.release(previous))
        self.clear()

    def recover(self) -> bool:
        with (self.root / ".activation.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if not self.journal.exists():
                return False
            pending = json.loads(self.journal.read_text(encoding="utf-8"))
            if not isinstance(pending, dict) or set(pending) != {"previous", "candidate"}:
                raise TransactionError("Invalid pending transaction")
            previous, candidate = pending["previous"], pending["candidate"]
            if not all(isinstance(value, str) and RELEASE.fullmatch(value) for value in (previous, candidate)):
                raise TransactionError("Invalid release in pending transaction")
            self.restore(previous, candidate)
            return True

    def activate(self, name: str) -> bool:
        candidate = f"releases/{name}"
        with (self.root / ".activation.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if self.journal.exists():
                raise TransactionError("Recover the pending transaction before activating")
            previous = os.readlink(self.root / "active")
            old = self.release(previous)
            new = self.release(candidate)
            if candidate == previous:
                return False
            # Establish that there is a working target to roll back to before touching it.
            self.validate(old)
            self.verify(old)
            self.validate(new)
            self.save_pending(previous, candidate)
            try:
                self.set_active(candidate)
                self.reload(self.root / "active" / "Caddyfile")
                self.verify(new)
            except Exception as error:
                try:
                    self.restore(previous, candidate)
                except Exception as recovery:
                    raise TransactionError("Activation failed; recovery remains pending") from recovery
                raise TransactionError("Activation failed; previous release restored and verified") from error
            self.clear()
            return True


def main() -> None:
    parser = argparse.ArgumentParser(description="Prepare a Caddy TLS candidate without activating it")
    parser.add_argument("root", type=Path)
    parser.add_argument("name")
    parser.add_argument("domain")
    parser.add_argument("rendered", type=Path)
    parser.add_argument("previous", type=Path)
    parser.add_argument("certificate", type=Path)
    parser.add_argument("key", type=Path)
    args = parser.parse_args()
    try:
        candidate = prepare_release(args.root, args.name, args.domain, args.rendered.read_text(),
                                    args.previous.read_text(), args.certificate.read_bytes(), args.key.read_bytes())
    except (OSError, ValueError, TransactionError) as error:
        parser.exit(1, f"Caddy candidate not prepared: {error}\n")
    print(candidate)


if __name__ == "__main__":
    main()
