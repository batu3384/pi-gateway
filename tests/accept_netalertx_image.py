"""Exercise the pinned NetAlertX image without host networking or production data."""

from contextlib import closing
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tempfile
import time
import unittest
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[1]
PORT = 20214
UID = 20211
LABEL = "org.prometheus.netalertx-fixture"
MAC = "02:00:00:00:d0:01"
NEIGHBOR = "02:00:00:00:d0:02"
DATABASE = Path("/data/db/app.db")
FIXTURE_SCRIPT = Path("/fixture/accept_netalertx_image.py")
FIXTURE_LIB = Path("/fixture/lib")


def seed_inventory(db, guid):
    db.executescript("""
        CREATE TABLE FixtureWrites (mac TEXT, field TEXT);
        CREATE TRIGGER FixtureWriteName AFTER UPDATE OF devName ON Devices
        BEGIN INSERT INTO FixtureWrites VALUES (NEW.devMac, 'name'); END;
        CREATE TRIGGER FixtureWriteArchive AFTER UPDATE OF devIsArchived ON Devices
        BEGIN INSERT INTO FixtureWrites VALUES (NEW.devMac, 'archive'); END;
    """)
    db.executemany("""
        INSERT INTO Devices (
            devMac, devGUID, devName, devNameSource, devOwner, devType, devFavorite,
            devComments, devFirstConnection, devLastConnection, devLastIP
        ) VALUES (?, ?, ?, 'USER', 'Fixture Owner', 'Other', 1, 'Keep comments',
                  '2025-01-01 10:00:00', '2025-01-01 10:01:00', '192.0.2.2')
    """, ((MAC, guid, "Initial label"), (NEIGHBOR, str(uuid4()), "Do not touch")))
    db.execute("""
        INSERT INTO Events (eveMac, eveIp, eveDateTime, eveEventType, eveAdditionalInfo, evePendingAlertEmail)
        VALUES (?, '192.0.2.2', '2025-01-01 10:00:00', 'Connected', 'Preserve event', 0)
    """, (MAC,))
    db.execute("""
        INSERT INTO Sessions (sesMac, sesIp, sesEventTypeConnection, sesDateTimeConnection,
                              sesEventTypeDisconnection, sesDateTimeDisconnection, sesStillConnected)
        VALUES (?, '192.0.2.2', 'Connected', '2025-01-01 10:00:00',
                'Disconnected', '2025-01-01 10:01:00', 0)
    """, (MAC,))


class ImageContract(unittest.TestCase):
    def test_inventory_preview_write_and_readback(self):
        if (Path(__file__).resolve() != FIXTURE_SCRIPT or not Path("/.dockerenv").is_file()
                or not os.environ.get("PROMETHEUS_FIXTURE") or os.geteuid() != UID):
            self.fail("This test may only seed the generated container's database")
        self.assertEqual(set(os.listdir("/sys/class/net")), {"lo"})
        sys.path.insert(0, str(FIXTURE_LIB))
        from netalert_inventory import open_db, sync_names
        from netalertx_control import APIError, NetAlertXControl
        from netalertx_operations import ArchiveBackups, Intent, InventoryOperations

        token = json.loads(os.environ["APP_CONF_OVERRIDE"])["API_TOKEN"]
        client = NetAlertXControl(token, PORT)
        deadline = time.monotonic() + 90
        while True:
            try:
                client.read(MAC)
            except APIError as error:
                if str(error) == "not_found":
                    break
                if time.monotonic() >= deadline:
                    self.fail(f"NetAlertX API did not become ready: {error}")
                time.sleep(0.5)
            else:
                self.fail("The test requires an empty inventory at its generated MAC")

        guid = str(uuid4())
        with closing(open_db(DATABASE, "rw")) as db, db:
            seed_inventory(db, guid)

        with self.assertRaisesRegex(APIError, "^forbidden$"):
            NetAlertXControl(secrets.token_hex(16), PORT).read(MAC)
        neighbor = client.read(NEIGHBOR)
        self.assertEqual(str(client.read(MAC).guid), guid)
        with tempfile.TemporaryDirectory(prefix="prometheus-inventory-") as temporary:
            directory = Path(temporary)
            backups = directory / "backup"
            backups.mkdir(mode=0o700)
            ops = InventoryOperations(directory, client, lambda who, _: "fixture-v1" if who == "fixture" else None,
                                      archive_backups=ArchiveBackups(DATABASE, backups))

            rename = Intent("rename", MAC, "Toplantı Odası")
            preview = ops.preview("fixture", rename)
            self.assertEqual(client.read(MAC).name, "Initial label")
            self.assertEqual(ops.confirm("fixture", preview.id, rename, preview.proof), "verified")
            with closing(open_db(DATABASE, "rw")) as db, db:
                db.execute("BEGIN IMMEDIATE")
                self.assertEqual(sync_names(db, {MAC: "Router label"}, {MAC: "Local alias"}), 0)
            self.assertEqual(client.read(MAC).name, "Toplantı Odası")

            archive = Intent("archive", MAC)
            preview = ops.preview("fixture", archive)
            backup = backups / f"archive-{preview.id}.db"
            self.assertFalse(backup.exists())
            self.assertEqual(ops.confirm("fixture", preview.id, archive, preview.proof), "verified")
            self.assertTrue(client.read(MAC).archived)
            self.assertEqual(ops.confirm("fixture", preview.id, archive, preview.proof), "verified")
            self.assertEqual(list(backups.iterdir()), [backup])
            with closing(open_db(backup, "ro")) as db:
                self.assertEqual(db.execute("PRAGMA quick_check").fetchall(), [("ok",)])
                self.check_preserved(db, guid)
            with closing(open_db(DATABASE, "ro")) as db:
                self.check_preserved(db, guid, archived=True)

            restore = Intent("restore", MAC)
            preview = ops.preview("fixture", restore)
            self.assertEqual(ops.confirm("fixture", preview.id, restore, preview.proof), "verified")
            self.assertFalse(client.read(MAC).archived)
            self.assertEqual(client.read(NEIGHBOR), neighbor)
            with closing(open_db(DATABASE, "ro")) as db:
                self.check_preserved(db, guid)
                self.assertEqual(db.execute("SELECT mac, field FROM FixtureWrites ORDER BY rowid").fetchall(),
                                 [(MAC, "name"), (MAC, "archive"), (MAC, "archive")])

    def check_preserved(self, db, guid, *, archived=False):
        self.assertEqual(db.execute("""
            SELECT devGUID, devName, devNameSource, devOwner, devType, devFavorite, devComments, devIsArchived
            FROM Devices WHERE devMac=?
        """, (MAC,)).fetchone(),
                         (guid, "Toplantı Odası", "USER", "Fixture Owner", "Other", 1, "Keep comments", int(archived)))
        self.assertEqual(db.execute("SELECT eveAdditionalInfo FROM Events WHERE eveMac=?", (MAC,)).fetchall(),
                         [("Preserve event",)])
        self.assertEqual(db.execute("SELECT sesDateTimeDisconnection FROM Sessions WHERE sesMac=?", (MAC,)).fetchall(),
                         [("2025-01-01 10:01:00",)])


def run_fixture():
    if os.environ.get("GITHUB_ACTIONS") != "true" or sys.platform != "linux":
        raise SystemExit("Requires the disposable Linux CI Docker runner")
    compose = (ROOT / "compose/docker-compose.yml").read_text()
    pinned = re.search(r"(?m)^  netalertx:\n    image: (ghcr\.io/netalertx/netalertx:[^@\s]+@sha256:[0-9a-f]{64})$", compose)
    if pinned is None:
        raise SystemExit("Expected the pinned NetAlertX image from Compose")
    name = f"prometheus-netalertx-ci-{uuid4().hex}"
    marker = f"{LABEL}={name}"
    token = secrets.token_hex(24)
    environment = {
        **os.environ,
        "PROMETHEUS_FIXTURE": name,
        "APP_CONF_OVERRIDE": json.dumps({
            "API_TOKEN": token,
            "GRAPHQL_PORT": str(PORT),
            "SCAN_SUBNETS": "['127.0.0.1/32 --interface=lo']",
            "DBCLNP_RUN": "disabled",
            "VNDRPDT_RUN": "disabled",
            "INTRNT_RUN": "disabled",
        }),
    }
    mounts = [
        f"type=bind,src={ROOT / 'scripts/lib' / module},dst={FIXTURE_LIB / module},readonly"
        for module in ("modem_inventory.py", "netalert_inventory.py", "netalertx_control.py", "netalertx_operations.py")
    ]

    def docker(*args, timeout=15, check=True):
        result = subprocess.run(["docker", "--host", "unix:///var/run/docker.sock", *args], env=environment,
                                capture_output=True, text=True, timeout=timeout)
        stdout = result.stdout.replace(token, "[redacted]").strip()
        stderr = result.stderr.replace(token, "[redacted]").strip()
        if check and result.returncode:
            raise RuntimeError(f"docker {args[0]} exited {result.returncode}: {stderr or stdout}")
        return stdout, stderr

    def fixture_id():
        found, _ = docker("ps", "-aq", "--no-trunc", "--filter", f"label={marker}")
        if found and not re.fullmatch(r"[0-9a-f]{64}", found):
            raise RuntimeError("Refusing to manage a non-unique fixture container")
        return found

    try:
        output, _ = docker(
            "run", "-d", "--name", name, "--label", marker, "--network", "none", "--restart", "no",
            "--cap-add", "NET_RAW", "--cap-add", "NET_ADMIN", "--cap-add", "NET_BIND_SERVICE",
            "--env", "PROMETHEUS_FIXTURE", "--env", "APP_CONF_OVERRIDE", "--env", f"GRAPHQL_PORT={PORT}",
            "--env", f"PUID={UID}", "--env", f"PGID={UID}",
            "--env", "LISTEN_ADDR=127.0.0.1", "--env", "LOADED_PLUGINS=['UI','MAINT']",
            "--mount", "type=volume,dst=/data,volume-nocopy",
            "--tmpfs", "/tmp:mode=1777",
            "--mount", f"type=bind,src={Path(__file__).resolve()},dst={FIXTURE_SCRIPT},readonly",
            *(argument for mount in mounts for argument in ("--mount", mount)),
            pinned[1], timeout=95,
        )
        if not output or output != fixture_id():
            raise RuntimeError("Docker did not return the generated fixture identity")
        stdout, stderr = docker("exec", "--user", f"{UID}:{UID}", output, "python3", "-B", str(FIXTURE_SCRIPT),
                                "--inside-fixture", timeout=120)
        for text in (stdout, stderr):
            if text:
                print(text, flush=True)
    except (RuntimeError, subprocess.TimeoutExpired):
        if container := fixture_id():
            stdout, stderr = docker("logs", "--tail", "60", container, check=False)
            for text in (stdout, stderr):
                if text:
                    print(text, file=sys.stderr, flush=True)
        raise
    finally:
        if container := fixture_id():
            docker("rm", "-fv", container)


if __name__ == "__main__":
    if sys.argv[1:] == ["--inside-fixture"]:
        unittest.main(argv=[sys.argv[0]], verbosity=2)
    elif not sys.argv[1:]:
        run_fixture()
    else:
        raise SystemExit("Unexpected arguments")
