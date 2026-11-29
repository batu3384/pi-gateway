#!/usr/bin/env python3
"""Reconcile pi-gateway UFW rules without closing ports in between.

    ufw-reconcile.py mark    owned rules get the comment "pi-gateway-stale <name>"
    ufw-reconcile.py sweep   rules still marked stale are deleted

setup-firewall.sh runs "mark", re-adds every desired rule (re-adding a rule with a
new comment updates it in place, so identical rules flip back without a gap and new
ones are appended), then runs "sweep". Rules owned by other helpers are left alone.
"""
from __future__ import annotations

import os
import re
import shlex
import subprocess
import sys

STALE = "pi-gateway-stale "
OWNED_PREFIX = "pi-gateway "
OTHER_OWNERS = {"pi-gateway dns6-gua", "pi-gateway dns6-gua-dot"}  # sync-ipv6-dns-firewall.sh
UFW = os.environ.get("UFW_BIN", "ufw")
RULE = re.compile(r"^ufw (.+) comment '(.*)'$")


def ufw(*args: str) -> str:
    return subprocess.run([UFW, *args], capture_output=True, text=True, check=True).stdout


def rules() -> list[tuple[list[str], str]]:
    found = []
    for line in ufw("show", "added").splitlines():
        m = RULE.match(line.strip())
        if m:
            found.append((shlex.split(m.group(1)), m.group(2)))
    return found


def mark() -> int:
    n = 0
    for spec, comment in rules():
        if comment.startswith(OWNED_PREFIX) and comment not in OTHER_OWNERS:
            ufw(*spec, "comment", STALE + comment[len(OWNED_PREFIX):])
            n += 1
    return n


def sweep() -> int:
    n = 0
    for spec, comment in rules():
        if comment.startswith(STALE):
            ufw(*(["route", "delete", *spec[1:]] if spec[0] == "route" else ["delete", *spec]))
            print(f"[ufw-reconcile] removed stale rule: {comment[len(STALE):]}")
            n += 1
    return n


def main() -> int:
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    if mode not in ("mark", "sweep"):
        print(__doc__.strip(), file=sys.stderr)
        return 2
    count = mark() if mode == "mark" else sweep()
    print(f"[ufw-reconcile] {mode}: {count} rule(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
