"""Run the unmodified systemd worker and a loopback sshd on a disposable CI VM."""

from contextlib import ExitStack, contextmanager
import os
from pathlib import Path
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time


ROOT = Path(__file__).resolve().parents[1]
ACCOUNT = "prometheus-restart"
POLICY = Path("/etc/prometheus-restart/policy.json")
STATE = Path("/var/lib/prometheus-restart")
LIBRARY = Path("/usr/local/lib/prometheus-restart")
SOCKET = Path("/run/prometheus-restart/broker.sock")
UNIT_DIRECTORY = Path("/run/systemd/system")
SOCKET_UNIT = "prometheus-restart.socket"
WORKER_UNIT = "prometheus-restart@.service"


def command(*args, **kwargs):
    return subprocess.run(args, capture_output=True, timeout=12, **kwargs)


def require(condition, message):
    if not condition:
        raise AssertionError(message)


def stop_sshd(server):
    if server.poll() is None:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=5)


def stop_socket():
    command("systemctl", "stop", SOCKET_UNIT, check=True)
    workers = command("systemctl", "list-units", "--all", "--plain", "--no-legend",
                      "prometheus-restart@*.service", check=True).stdout.decode().splitlines()
    names = [row.split()[0] for row in workers if row.strip()]
    if names:
        command("systemctl", "stop", *names, check=True)


@contextmanager
def endpoint():
    require(sys.platform == "linux" and os.geteuid() == 0 and os.environ.get("GITHUB_ACTIONS") == "true"
            and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
            and os.environ.get("PROMETHEUS_DOCKER_PILOT") == "1", "Requires the disposable, opt-in Linux CI VM")
    require(UNIT_DIRECTORY.is_dir(), "A running systemd instance is required")
    for path in (POLICY.parent, STATE, LIBRARY, SOCKET.parent,
                 *(UNIT_DIRECTORY / name for name in (SOCKET_UNIT, WORKER_UNIT))):
        require(not os.path.lexists(path), f"Refusing existing pilot path: {path}")
    for name in (SOCKET_UNIT, WORKER_UNIT):
        require(command("systemctl", "cat", name).returncode != 0, f"Refusing installed pilot unit: {name}")
    for database in ("passwd", "group"):
        require(command("getent", database, ACCOUNT).returncode == 2, f"Refusing existing {database} entry")

    with ExitStack() as cleanup:
        password_hash = command("openssl", "passwd", "-6", "-stdin", input=os.urandom(24).hex().encode(),
                                check=True).stdout
        command("useradd", "--no-create-home", "--user-group", "--shell", "/bin/sh", ACCOUNT, check=True)
        cleanup.callback(command, "userdel", ACCOUNT, check=True)
        command("chpasswd", "-e", input=ACCOUNT.encode() + b":" + password_hash, check=True)
        require(command("id", "-Gn", ACCOUNT, check=True).stdout.split() == [ACCOUNT.encode()],
                "The SSH account must have only its own group")
        gid = int(command("id", "-g", ACCOUNT, check=True).stdout)

        POLICY.parent.mkdir(mode=0o700)
        cleanup.callback(shutil.rmtree, POLICY.parent)
        LIBRARY.mkdir(mode=0o755)
        cleanup.callback(shutil.rmtree, LIBRARY)
        for suffix in ("broker", "pilot", "ssh"):
            name = f"prometheus-restart-{suffix}.py"
            shutil.copyfile(ROOT / "scripts/lib" / name, LIBRARY / name)
            (LIBRARY / name).chmod(0o644)

        SOCKET.parent.mkdir(mode=0o755)
        cleanup.callback(SOCKET.parent.rmdir)

        def remove_state():
            if STATE.is_dir():
                shutil.rmtree(STATE)

        cleanup.callback(remove_state)
        cleanup.callback(command, "systemctl", "daemon-reload", check=True)
        for name in (SOCKET_UNIT, WORKER_UNIT):
            destination = UNIT_DIRECTORY / name
            with destination.open("xb") as output:
                cleanup.callback(destination.unlink)
                output.write((ROOT / "host/systemd" / name).read_bytes())
        command("systemd-analyze", "verify", *(UNIT_DIRECTORY / name for name in (SOCKET_UNIT, WORKER_UNIT)), check=True)
        cleanup.callback(stop_socket)
        command("systemctl", "daemon-reload", check=True)
        command("systemctl", "start", SOCKET_UNIT, check=True)
        info = SOCKET.stat()
        require(stat.S_ISSOCK(info.st_mode) and stat.S_IMODE(info.st_mode) == 0o660
                and info.st_uid == 0 and info.st_gid == gid, "Unexpected socket ownership or permissions")

        # Root can open the socket, so this specifically tests the worker's independent peer UID check.
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as wrong_peer:
            wrong_peer.settimeout(3)
            wrong_peer.connect(str(SOCKET))
            try:
                wrong_peer.sendall(b'{"version":1,"action":"preview"}\n')
                wrong_peer.shutdown(socket.SHUT_WR)
                require(wrong_peer.recv(1025) == b"", "Worker answered the wrong peer UID")
            except (BrokenPipeError, ConnectionResetError):
                pass

        ssh_root = Path(cleanup.enter_context(tempfile.TemporaryDirectory(prefix="restart-accept-", dir="/run")))
        ssh_root.chmod(0o711)
        run_sshd = Path("/run/sshd")
        if not run_sshd.exists():
            run_sshd.mkdir(mode=0o755)
            cleanup.callback(run_sshd.rmdir)
        for name in ("host", "client", "different"):
            command("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", ssh_root / name, check=True)
        authorized = ssh_root / "authorized_keys"
        authorized.write_text("restrict " + (ssh_root / "client.pub").read_text())
        authorized.chmod(0o644)
        for target, source in (("known_hosts", "host"), ("wrong_hosts", "different")):
            fields = (ssh_root / f"{source}.pub").read_text().split()[:2]
            (ssh_root / target).write_text(f"{ACCOUNT} {' '.join(fields)}\n")
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as reservation:
            reservation.bind(("127.0.0.1", 0))
            port = reservation.getsockname()[1]
        config = ssh_root / "sshd_config"
        values = {"Port": port, "HostKey": ssh_root / "host", "AuthorizedKeysFile": authorized,
                  "PidFile": ssh_root / "sshd.pid"}
        template = (ROOT / "host/prometheus-restart.sshd_config").read_text().splitlines()
        config.write_text("\n".join(
            f"{line.split()[0]} {values[line.split()[0]]}"
            if line.split() and line.split()[0] in values else line for line in template
        ) + "\n")
        command("/usr/sbin/sshd", "-t", "-f", config, check=True)
        settings = command("/usr/sbin/sshd", "-T", "-f", config, check=True).stdout.splitlines()
        require([line for line in settings if line.startswith(b"listenaddress ")]
                == [f"listenaddress 127.0.0.1:{port}".encode()], "Test sshd must listen on IPv4 loopback only")
        log = cleanup.enter_context((ssh_root / "sshd.log").open("wb"))
        server = subprocess.Popen(["/usr/sbin/sshd", "-D", "-e", "-f", config], stderr=log)
        cleanup.callback(stop_sshd, server)

        def ssh(*options, remote=ACCOUNT, user=ACCOUNT, key="client", pins="known_hosts", payload=b"", tty="-T"):
            destination = ["-l", user, "--", "127.0.0.1"]
            if remote is not None:
                destination.append(remote)
            return subprocess.run(
                ["ssh", "-F", "/dev/null", tty, "-p", str(port), "-i", str(ssh_root / key),
                 "-o", "BatchMode=yes", "-o", "IdentityAgent=none", "-o", "IdentitiesOnly=yes",
                 "-o", "CertificateFile=none", "-o", "StrictHostKeyChecking=yes",
                 "-o", "GlobalKnownHostsFile=/dev/null", "-o", f"UserKnownHostsFile={ssh_root / pins}",
                 "-o", f"HostKeyAlias={ACCOUNT}", "-o", "HostKeyAlgorithms=ssh-ed25519",
                 "-o", "ConnectionAttempts=1", "-o", "ConnectTimeout=2",
                 *options, *destination],
                input=payload, capture_output=True, timeout=32,
            )

        deadline = time.monotonic() + 5
        while True:
            result = ssh(remote=None)
            if b"Connection refused" not in result.stderr or time.monotonic() >= deadline:
                break
            time.sleep(0.1)
        require(result.returncode == 2 and not result.stdout,
                f"Standalone sshd did not reject an interactive shell: {result.stderr.decode(errors='replace')}")
        yield ssh
