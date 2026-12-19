#!/usr/bin/env python3
"""Pi Gateway ops broker — allowlisted privileged operations for the OpenBot agents.

Runs as root, one process per connection (pi-gateway-ops.socket, Accept=yes);
stdin/stdout are the client socket. The agents run sandboxed without sudo or
Docker access; this broker is their only way to inspect or repair the stack.
Requests are a single line of plain tokens — nothing reaches a shell.
"""
from __future__ import annotations

import fcntl
import os
import re
import subprocess
import sys
from pathlib import Path

LIB = Path(os.environ.get("PI_GATEWAY_LIB_DIR", "/usr/local/lib/pi-gateway"))
REMOTE_DIR = os.environ.get("REMOTE_DIR", "")
LOCK = Path("/run/pi-gateway-ops/actions.lock")
TOKEN = re.compile(r"^[A-Za-z0-9._:@-]{1,64}$")
UNIT = re.compile(
    r"^(pi-gateway-[a-z0-9-]+|pi-ssd-[a-z0-9-]+|pi-data-[a-z0-9-]+|"
    r"pi-fleet-[a-z0-9-]+|pi-personal-[a-z0-9-]+|pi-cpufreq|openbot)\.(service|timer)$"
)
MAX_OUTPUT = 64 * 1024
READ_TIMEOUT, ACTION_TIMEOUT = 90, 360

READ_SCRIPTS = {
    "status": ["gateway-status.sh"],
    "snapshot": ["jarvis-snapshot.sh"],
    "brief": ["jarvis-health-brief.sh"],
}
REPORTS = {
    "blackbox", "performance", "forecast",
    "dns", "ssd", "backup", "adguard", "turns", "network", "modem", "logs", "internet",
    "overview", "fleet", "routines", "providers", "automation", "resources", "services",
    "incidents", "deliveries", "security", "spider", "dijitaluni", "audit",
}
ACTION_SCRIPTS = {
    "recover-stack": ["recover-stack.sh"],
    "restart-monitoring": ["restart-monitoring-stack.sh"],
    "health-check": ["health-check.sh"],
}
HELP = """pi-gateway-ops commands:
  status | snapshot | brief          read-only status cards
  report dns|ssd|backup|adguard|turns|network|modem|logs|internet
  report overview|fleet|routines|providers|automation|resources|services
  report incidents|deliveries|security|spider|dijitaluni|audit
  report blackbox|performance|forecast
  report blackbox <unix-seconds>
  modem status | clients | ping <host>
  modem dhcp-reserve <mac> <ip> <name> | dhcp-unreserve <mac>
  modem guest-wifi on|off | reboot [confirm]
  network aliases | trust <mac> <name> | untrust <mac>
  ps                                 container states
  logs <container> [lines<=300]      container logs
  journal <unit> [lines<=300]        pi-gateway/fleet/openbot unit journal
  restart <container>                restart one stack container
  recover-stack | restart-monitoring | health-check
  recover [confirm]                  SSD recovery (two-step confirmation)
"""


def pi_user() -> str:
    m = re.match(r"^/home/([a-z_][a-z0-9_-]*)/", REMOTE_DIR + "/")
    if not m:
        raise SystemExit("REMOTE_DIR is not under /home/<user>")
    return m.group(1)


def as_user(script: list[str], *args: str) -> list[str]:
    return ["runuser", "-u", pi_user(), "--", "env", f"REMOTE_DIR={REMOTE_DIR}", "LC_ALL=C.UTF-8",
            "bash", str(LIB / "scripts/pi" / script[0]), *script[1:], *args]


def docker_project_filter() -> list[str]:
    project_dir = str(Path(REMOTE_DIR) / "compose")
    return ["--filter", f"label=com.docker.compose.project.working_dir={project_dir}"]


def stack_containers() -> set[str]:
    out = subprocess.run(["docker", "ps", "-a", *docker_project_filter(),
                          "--format", "{{.Names}}"], capture_output=True, text=True, timeout=20)
    return {n for n in out.stdout.split() if TOKEN.match(n)}


def lines_arg(args: list[str]) -> str:
    n = args[0] if args else "80"
    if not n.isdigit() or not 1 <= int(n) <= 300:
        raise ValueError("lines must be 1..300")
    return n


def as_root(script: str, *args: str) -> list[str]:
    return ["env", f"REMOTE_DIR={REMOTE_DIR}", "LC_ALL=C.UTF-8",
            "bash", str(LIB / "scripts/pi" / script), *args]


def as_user_py(script: str, *args: str) -> list[str]:
    return ["runuser", "-u", pi_user(), "--", "env", f"REMOTE_DIR={REMOTE_DIR}", "LC_ALL=C.UTF-8",
            "python3", "-B", str(LIB / "scripts/lib" / script), *args]


def plan(tokens: list[str]) -> tuple[list[str], bool]:
    """Map a request to (argv, is_action). Raises ValueError for anything not allowlisted."""
    cmd, args = tokens[0], tokens[1:]
    if cmd in READ_SCRIPTS and not args:
        return as_user(READ_SCRIPTS[cmd]), False
    if cmd == "report" and len(args) == 1 and args[0] in REPORTS:
        return as_user(["ops-report.sh", "--stdout"], args[0]), False
    if cmd == "report" and len(args) == 2 and args[0] == "blackbox" and re.fullmatch("[0-9]{10}", args[1]):
        return as_user_py("infra_intel.py", *args), False
    if cmd == "report" and len(args) == 2 and args[0] == "performance" and re.fullmatch(r"[\w.-]{1,40}", args[1]):
        return as_user_py("infra_intel.py", *args), False
    if cmd == "modem" and args:
        sub, rest = args[0], args[1:]
        if sub in ("status", "clients") and not rest:
            return as_root("modem-ctl.sh", sub), False
        if sub == "ping" and len(rest) == 1:
            return as_root("modem-ctl.sh", "ping", rest[0]), False
        if sub == "dhcp-reserve" and len(rest) == 3:
            return as_root("modem-ctl.sh", "dhcp-reserve", *rest), True
        if sub == "dhcp-unreserve" and len(rest) == 1:
            return as_root("modem-ctl.sh", "dhcp-unreserve", rest[0]), True
        if sub == "guest-wifi" and rest in (["on"], ["off"]):
            return as_root("modem-ctl.sh", "guest-wifi", rest[0]), True
        if sub == "reboot" and rest in ([], ["confirm"]):
            return as_root("modem-ctl.sh", "reboot", *rest), True
        raise ValueError("modem subcommand not allowed")
    if cmd == "network" and args:
        sub, rest = args[0], args[1:]
        if sub == "aliases" and not rest:
            return as_user_py("network_intel.py", "aliases", "--remote-dir", REMOTE_DIR), False
        if sub == "trust" and len(rest) == 2:
            return as_user_py("network_intel.py", "trust", "--remote-dir", REMOTE_DIR, "--mac", rest[0], "--name", rest[1]), True
        if sub == "untrust" and len(rest) == 1:
            return as_user_py("network_intel.py", "untrust", "--remote-dir", REMOTE_DIR, "--mac", rest[0]), True
        raise ValueError("network subcommand not allowed")
    if cmd == "ps" and not args:
        return ["docker", "ps", "-a", *docker_project_filter(), "--format", "table {{.Names}}\t{{.Status}}"], False
    if cmd == "logs" and 1 <= len(args) <= 2:
        if args[0] not in stack_containers():
            raise ValueError("unknown container")
        return ["docker", "logs", "--tail", lines_arg(args[1:]), args[0]], False
    if cmd == "journal" and 1 <= len(args) <= 2:
        if not UNIT.match(args[0]):
            raise ValueError("unit not allowed")
        return ["journalctl", "-u", args[0], "-n", lines_arg(args[1:]), "--no-pager", "-o", "short-iso"], False
    if cmd == "restart" and len(args) == 1:
        if args[0] not in stack_containers():
            raise ValueError("unknown container")
        return ["docker", "restart", args[0]], True
    if cmd in ACTION_SCRIPTS and not args:
        return as_user(ACTION_SCRIPTS[cmd]), True
    if cmd == "recover" and args in ([], ["confirm"]):
        return as_user(["ops-report.sh", "--stdout", "recover"], *(["onay"] if args else [])), True
    raise ValueError("command not allowed")


def respond(text: str, rc: int) -> int:
    data = text.encode("utf-8", "replace")
    if len(data) > MAX_OUTPUT:
        data = data[:MAX_OUTPUT] + b"\n[output truncated]\n"
    sys.stdout.buffer.write(data + f"\n[pi-gateway-ops] exit={rc}\n".encode())
    sys.stdout.flush()
    return rc


def main() -> int:
    raw = sys.stdin.buffer.readline(513)
    try:
        tokens = raw.decode("utf-8").split()
        if not tokens or len(raw) > 512 or not all(TOKEN.match(t) for t in tokens):
            raise ValueError("malformed request")
        if tokens == ["help"]:
            return respond(HELP, 0)
        argv, is_action = plan(tokens)
    except (UnicodeDecodeError, ValueError, subprocess.SubprocessError) as exc:
        print(f"pi-gateway-ops: rejected: {exc}", file=sys.stderr)
        return respond(f"rejected: {exc}\n\n{HELP}", 2)
    lock = None
    if is_action:
        LOCK.parent.mkdir(parents=True, exist_ok=True)
        lock = open(LOCK, "w", encoding="utf-8")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return respond("busy: another maintenance action is running", 75)
    print(f"pi-gateway-ops: {' '.join(tokens)}", file=sys.stderr)
    try:
        proc = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              timeout=ACTION_TIMEOUT if is_action else READ_TIMEOUT)
        rc, out = proc.returncode, proc.stdout + proc.stderr
    except subprocess.TimeoutExpired:
        rc, out = 124, "timeout"
    print(f"pi-gateway-ops: {tokens[0]} exit={rc}", file=sys.stderr)
    return respond(out, rc)


def self_check() -> None:
    global REMOTE_DIR
    REMOTE_DIR = "/home/pi/pi-gateway"
    assert plan(["status"])[0][-1].endswith("gateway-status.sh")
    assert plan(["report", "dns"])[0][-2:] == ["--stdout", "dns"]
    assert plan(["recover", "confirm"])[1] is True and plan(["recover", "confirm"])[0][-1] == "onay"
    assert plan(["journal", "pi-gateway-health.service", "50"])[0][:3] == ["journalctl", "-u", "pi-gateway-health.service"]
    assert plan(["modem", "status"])[1] is False and plan(["modem", "status"])[0][-1] == "status"
    assert plan(["modem", "clients"])[1] is False and plan(["modem", "clients"])[0][-1] == "clients"
    assert plan(["modem", "ping", "1.1.1.1"])[1] is False
    assert plan(["modem", "guest-wifi", "off"])[1] is True
    assert plan(["modem", "dhcp-reserve", "aa:bb:cc:dd:ee:01", "192.168.1.55", "mac"])[1] is True
    assert plan(["modem", "reboot", "confirm"])[1] is True
    assert plan(["network", "aliases"])[1] is False
    assert plan(["network", "trust", "aa:bb:cc:dd:ee:01", "MacBook"])[1] is True
    assert plan(["network", "untrust", "aa:bb:cc:dd:ee:01"])[1] is True
    for bad in (["journal", "ssh.service"], ["report", "x"], ["status", "extra"], ["rm"],
                ["journal", "openbot.service", "999"], ["modem"], ["modem", "reset"],
                ["modem", "guest-wifi", "maybe"], ["modem", "reboot", "now"],
                ["network"], ["network", "wipe"], ["network", "trust", "aa:bb"]):
        try:
            plan(bad)
        except ValueError:
            continue
        raise AssertionError(f"accepted {bad}")
    assert not TOKEN.match("a;b") and not TOKEN.match("$(x)") and TOKEN.match("adguard")
    print("[ops-broker] self-check OK")


if __name__ == "__main__":
    if "--self-check" in sys.argv:
        self_check()
        sys.exit(0)
    # The command's exit code travels in-band to the client; a rejected or failing
    # request must not leave a failed unit instance behind (health/smoke alert on those).
    main()
    sys.exit(0)
