"""Exercise the actual OpenSSH policy in a disposable Linux container."""

import json
import os
from pathlib import Path
import secrets
import subprocess
import tempfile
import time


ROOT = Path(__file__).resolve().parents[1]
USER = "prometheus-observer"


def command(*args, **kwargs):
    return subprocess.run(args, capture_output=True, timeout=12, **kwargs)


def expect(result, check, label):
    if not check:
        raise AssertionError(f"{label}: exit={result.returncode}; {result.stderr.decode(errors='replace')}")


def exercise():
    if os.geteuid() != 0 or not Path("/.dockerenv").exists():
        raise SystemExit("Run inside the disposable Linux Docker container only")
    unusable_password = secrets.token_hex().encode()
    hashed = command("openssl", "passwd", "-6", "-stdin", input=unusable_password, check=True).stdout
    command("useradd", "--no-create-home", "--user-group", "--shell", "/bin/sh", USER, check=True)
    command("chpasswd", "-e", input=USER.encode() + b":" + hashed, check=True)
    groups = command("id", "-Gn", USER, check=True).stdout.split()
    if groups != [USER.encode()]:
        raise AssertionError("Unexpected supplementary observer privileges")
    Path("/run/sshd").mkdir(mode=0o755, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="observer-accept-", dir="/run") as tmp:
        base = Path(tmp)
        base.chmod(0o711)
        for name in ("host", "client", "different"):
            command("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(base / name), check=True)
        auth = base / "authorized_keys"
        auth.write_text("restrict " + (base / "client.pub").read_text())
        auth.chmod(0o644)
        known = base / "known_hosts"
        wrong = base / "wrong_hosts"
        for path, name in ((known, "host.pub"), (wrong, "different.pub")):
            key = (base / name).read_text().split()[:2]
            path.write_text(f"{USER} {' '.join(key)}\n")

        config = base / "sshd_config"
        entrypoint = base / "prometheus-observer.py"
        command("install", "-m", "644", str(ROOT / "scripts/lib/prometheus-observer.py"), str(entrypoint), check=True)
        original = (ROOT / "host/prometheus-observer.sshd_config").read_text()
        replacements = {
            "HostKey": str(base / "host"),
            "AuthorizedKeysFile": str(auth),
            "PidFile": str(base / "sshd.pid"),
        }
        text = "\n".join(
            f"{line.split()[0]} {replacements[line.split()[0]]}"
            if line.split() and line.split()[0] in replacements else line
            for line in original.splitlines()
        )
        config.write_text(text.replace("/usr/local/lib/prometheus-observer/prometheus-observer.py", str(entrypoint)) + "\n")
        command("/usr/sbin/sshd", "-t", "-f", str(config), check=True)

        def ssh(*args, remote=USER, key="client", pins=known, payload=b"", tty="-T", user=USER):
            destination = ["--", f"{user}@127.0.0.1"]
            if remote is not None:
                destination.append(remote)
            return command("ssh", "-F", "/dev/null", tty, "-p", "2224", "-o", "BatchMode=yes",
                           "-o", "IdentitiesOnly=yes", "-o", "IdentityAgent=none", "-o", "ConnectTimeout=2",
                           "-o", f"UserKnownHostsFile={pins}", "-o", "GlobalKnownHostsFile=/dev/null",
                           "-o", f"HostKeyAlias={USER}", "-o", "StrictHostKeyChecking=yes", "-i", str(base / key),
                           *args, *destination, input=payload)

        payload = b'{"version":1,"operation":"capabilities"}\n'
        with (base / "sshd.log").open("wb") as log:
            server = subprocess.Popen(["/usr/sbin/sshd", "-D", "-e", "-f", str(config)], stderr=log)
            try:
                deadline = time.monotonic() + 5
                while True:
                    result = ssh(payload=payload)
                    if b"Connection refused" not in result.stderr or time.monotonic() >= deadline:
                        break
                    time.sleep(0.1)
                expect(result, result.returncode == 0, "authorized observer")
                reply = json.loads(result.stdout)
                if reply.get("readOnly") is not True or set(reply["operations"]) != {"capabilities", "host.health"}:
                    raise AssertionError("Unexpected observer capability list")
                health = ssh(payload=b'{"version":1,"operation":"host.health"}\n')
                expect(health, health.returncode == 0, "authorized host sample")
                sample = json.loads(health.stdout)
                if sample.get("source") != "linux.procfs" or sample["sample"]["uptimeSeconds"] is None:
                    raise AssertionError("No valid Linux uptime sample")
                for remote in ("id", None):
                    denied = ssh(remote=remote, payload=payload)
                    expect(denied, denied.returncode != 0 and not denied.stdout, "shell or arbitrary command")
                denied = ssh(payload=payload, key="different")
                expect(denied, denied.returncode == 255 and b"Permission denied" in denied.stderr, "unrecognized client key")
                denied = ssh(payload=payload, user="root")
                expect(denied, denied.returncode == 255 and b"Permission denied" in denied.stderr, "root login")
                denied = ssh(payload=payload, pins=wrong)
                expect(denied, denied.returncode == 255 and b"Host key verification failed" in denied.stderr, "host key pin")
                denied = ssh(tty="-tt", payload=payload)
                expect(denied, b"PTY allocation request failed" in denied.stderr, "PTY")
                denied = ssh("-N", "-o", "ExitOnForwardFailure=yes", "-R", "0:127.0.0.1:1", remote=None)
                expect(denied, denied.returncode == 255 and b"remote port forwarding failed" in denied.stderr, "forwarding")
            finally:
                server.terminate()
                server.wait(timeout=5)
    print("Observer login, real Linux metrics, host pin, command, PTY and forwarding checks passed.")


if __name__ == "__main__":
    exercise()
