"""Root-owned socket worker for the single gateway-state restart pilot."""

from dataclasses import dataclass
from hashlib import sha256
from http.client import HTTPConnection, HTTPException
import importlib.util
from ipaddress import IPv4Address, IPv4Network
import json
import os
from pathlib import Path
import pwd
import re
import socket
import stat
import subprocess
import sys
import time


def load_sibling(name):
    path = Path(__file__).with_name(f"prometheus-restart-{name}.py")
    spec = importlib.util.spec_from_file_location(f"prometheus_restart_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


pilot = load_sibling("pilot")
gateway = load_sibling("ssh")
POLICY_PATH = Path("/etc/prometheus-restart/policy.json")
STATE_PATH = Path("/var/lib/prometheus-restart")
SERVICE = "gateway-state"
MAX_HEALTH_BYTES = 16_384
DOCKER = ("/usr/bin/docker", "--host", "unix:///var/run/docker.sock")
BRIDGE_RANGES = tuple(map(IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))
INSPECT_FORMAT = (
    "{{json .Id}}\n{{json .Name}}\n{{json .Config.Labels}}\n"
    "{{json .State.Running}}\n{{json .State.StartedAt}}\n{{json .NetworkSettings.Networks}}"
)


@dataclass(frozen=True)
class Policy:
    project: str
    working_directory: str
    seal: str


def read_policy(path: Path) -> Policy | None:
    try:
        parent = path.parent.stat(follow_symlinks=False)
        if (not stat.S_ISDIR(parent.st_mode) or parent.st_uid != os.geteuid() or parent.st_mode & 0o022):
            return None
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
                return None
            raw = source.read(1025)
        if len(raw) > 1024:
            return None
        data = json.loads(raw, object_pairs_hook=pilot.unique_fields)
        if not isinstance(data, dict) or set(data) != {"project", "workingDirectory", "revision"}:
            return None
        project, directory, revision = data["project"], data["workingDirectory"], data["revision"]
        if (not all(isinstance(value, str) for value in (project, directory, revision))
                or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,62}", project)
                or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", revision)
                or "\0" in directory or "\n" in directory):
            return None
        working = Path(directory)
        if not working.is_absolute() or working.name != "compose" or ".." in working.parts or str(working) != directory:
            return None
        return Policy(project, directory, sha256(raw).hexdigest())
    except (OSError, ValueError, RecursionError):
        return None


def docker(*args, timeout):
    return subprocess.run([*DOCKER, *args], stdin=subprocess.DEVNULL, capture_output=True,
                          check=True, timeout=timeout, env={"PATH": "/usr/bin:/bin", "HOME": "/nonexistent"}).stdout


@dataclass(frozen=True)
class Container:
    id: str
    started_at: str
    address: str


class GatewayState:
    def __init__(self, policy: Policy, authorized, run=docker, probe=None):
        self.policy = policy
        self.authorized = authorized
        self.run = run
        self.probe = probe or self.http_ready
        self.previous = None

    def inspect(self) -> Container | None:
        try:
            raw = self.run("container", "inspect", "--format", INSPECT_FORMAT, SERVICE, timeout=2)
            if len(raw) > 16_384:
                return None
            container, name, labels, running, started, networks = (json.loads(line) for line in raw.splitlines())
            if (not isinstance(container, str) or not pilot.CONTAINER_ID.fullmatch(container)
                    or name != f"/{SERVICE}" or running is not True
                    or not isinstance(started, str) or not 20 <= len(started) <= 40
                    or labels.get("com.docker.compose.project") != self.policy.project
                    or labels.get("com.docker.compose.project.working_dir") != self.policy.working_directory
                    or labels.get("com.docker.compose.service") != SERVICE
                    or labels.get("com.docker.compose.oneoff", "").lower() != "false"
                    or set(networks) != {f"{self.policy.project}_default"}):
                return None
            address = IPv4Address(networks[f"{self.policy.project}_default"]["IPAddress"])
            if not any(address in network for network in BRIDGE_RANGES):
                return None
            return Container(container, started, str(address))
        except (AttributeError, KeyError, OSError, TypeError, ValueError, RecursionError, subprocess.SubprocessError):
            return None

    def identity(self):
        target = self.inspect()
        return target.id if target is not None else None

    def restart(self, container_id):
        target = self.inspect()
        if target is None or target.id != container_id or not self.authorized(gateway.ACCOUNT):
            raise pilot.NoRestartIssued()
        self.previous = target
        self.run("container", "restart", "--time", "3", target.id, timeout=8)

    def verify(self, container_id):
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline:
            target = self.inspect()
            if target is not None and target.id != container_id:
                return False
            if (target is not None and self.previous is not None
                    and target.started_at != self.previous.started_at
                    and self.probe(target.address) and self.inspect() == target):
                return True
            time.sleep(0.15)
        return False

    @staticmethod
    def http_ready(address, port=80):
        connection = HTTPConnection(address, port, timeout=1)
        try:
            connection.request("GET", "/state.json")
            with connection.getresponse() as response:
                if response.status != 200 or response.headers.get_content_type() != "application/json":
                    return False
                body = response.read(MAX_HEALTH_BYTES + 1)
                if len(body) > MAX_HEALTH_BYTES:
                    return False
                state = json.loads(body, object_pairs_hook=pilot.unique_fields)
                return (isinstance(state, dict) and isinstance(state.get("ts"), str)
                        and type(state.get("storage_degraded")) is int and state["storage_degraded"] in (0, 1))
        except (HTTPException, OSError, ValueError, RecursionError):
            return False
        finally:
            connection.close()


def responder(directory: Path, policy_path: Path, run=docker, probe=None):
    policy = read_policy(policy_path)
    if policy is None:
        return lambda *_: {"version": 1, "error": "not_authorized"}

    def authorization(principal):
        return policy.seal if principal == gateway.ACCOUNT and read_policy(policy_path) == policy else None

    target = GatewayState(policy, authorization, run, probe)
    return pilot.RestartPilot(directory, target.identity, authorization, target.restart, target.verify).respond


def main():
    if sys.platform != "linux" or os.geteuid() != 0 or sys.argv[1:]:
        return 2
    try:
        with socket.socket(fileno=0) as connection:
            if connection.family != socket.AF_UNIX or connection.getsockname() != gateway.SOCKET_PATH:
                return 2
            uid = pwd.getpwnam(gateway.ACCOUNT).pw_uid
            gateway.serve_connection(connection, uid, responder(STATE_PATH, POLICY_PATH))
    except (KeyError, OSError, ValueError):
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
