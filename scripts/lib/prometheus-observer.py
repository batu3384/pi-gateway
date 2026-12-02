#!/usr/bin/env python3
"""Local Prometheus v1 observer. No subprocesses, privileged reads, or writes."""
from __future__ import annotations

import datetime
import json
import math
import os
import signal
import sys
from pathlib import Path

VERSION = 1
MAX_REQUEST = 1024
OPERATIONS = ("capabilities", "host.health")
MAX_INT64 = 2**63 - 1


def unique_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
    fields: dict[str, object] = {}
    for key, value in pairs:
        if key in fields:
            raise ValueError("duplicate field")
        fields[key] = value
    return fields


def read_proc(name: str) -> str:
    with (Path("/proc") / name).open(encoding="ascii") as source:
        text = source.read(8193)
    if len(text) > 8192:
        raise ValueError("proc sample exceeds limit")
    return text


def host_health(read=read_proc) -> dict[str, object]:
    sample: dict[str, object] = {"uptimeSeconds": None, "load1": None, "memory": None}
    try:
        uptime = float(read("uptime").split()[0])
        if 0 <= uptime < MAX_INT64 and math.isfinite(uptime):
            sample["uptimeSeconds"] = int(uptime)
    except (OSError, ValueError, IndexError):
        pass
    try:
        load = float(read("loadavg").split()[0])
        if math.isfinite(load) and load >= 0:
            sample["load1"] = load
    except (OSError, ValueError, IndexError):
        pass
    try:
        values = {}
        for line in read("meminfo").splitlines():
            fields = line.split()
            if (len(fields) == 3 and fields[0] in {"MemTotal:", "MemAvailable:"}
                    and fields[2] == "kB" and fields[1].isascii() and fields[1].isdigit()):
                values[fields[0]] = int(fields[1]) * 1024
        total, available = values["MemTotal:"], values["MemAvailable:"]
        if 0 <= available <= total <= MAX_INT64 and total > 0:
            sample["memory"] = {"totalBytes": total, "availableBytes": available}
    except (OSError, ValueError, KeyError):
        pass
    return sample


def respond(raw: bytes, read=read_proc) -> dict[str, object]:
    reply: dict[str, object] = {"version": VERSION}
    if len(raw) > MAX_REQUEST:
        return {**reply, "error": "request_too_large"}
    if not raw.endswith(b"\n"):
        return {**reply, "error": "invalid_request"}
    try:
        req = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_fields)
    except (ValueError, RecursionError):
        return {**reply, "error": "invalid_request"}
    if (not isinstance(req, dict) or set(req) != {"version", "operation"}
            or type(req["version"]) is not int or not isinstance(req["operation"], str)):
        return {**reply, "error": "invalid_request"}
    if req["version"] != VERSION:
        return {**reply, "error": "unsupported_version"}
    operation = req["operation"]
    if operation not in OPERATIONS:
        return {**reply, "error": "unsupported_operation"}
    reply["operation"] = operation
    if operation == "capabilities":
        return {**reply, "operations": list(OPERATIONS), "readOnly": True}
    sample = host_health(read)
    sampled_at = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {**reply, "sampledAt": sampled_at, "source": "linux.procfs", "sample": sample}


if __name__ == "__main__":
    if sys.argv[1:]:
        if sys.argv[1:] != ["--ssh"] or os.environ.get("SSH_ORIGINAL_COMMAND") != "prometheus-observer":
            sys.exit(2)
        signal.alarm(5)
    print(json.dumps(respond(sys.stdin.buffer.readline(MAX_REQUEST + 1)),
                     separators=(",", ":"), allow_nan=False))
