from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
RESTIC = shutil.which("restic")
DATABASE = "data/netalertx/db/app.db"


@unittest.skipUnless(RESTIC, "Requires native restic")
class ResticOfflineDrillTests(unittest.TestCase):
    def test_pull_retains_older_copies_if_drill_or_marker_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            tools, backup, source = root / "bin", root / "mac", root / "source/backup"
            repo = root / "pi-repo"
            for path in (tools, backup, source / "config", source / "compose", source / "recovery",
                         (source / DATABASE).parent, root / "scripts/mac", root / "scripts/lib"):
                path.mkdir(parents=True, exist_ok=True)
            for name in ("mac/backup-pull.sh", "mac/backup-restore-drill.sh", "lib/common.sh",
                         "lib/env-file.sh", "lib/unified-login.sh", "lib/images.sh", "lib/recovery-sqlite.py"):
                shutil.copy2(ROOT / "scripts" / name, root / "scripts" / name)
            env = dict(PATH=f"{tools}:{os.environ['PATH']}", HOME=directory, TMPDIR=directory,
                       MAC_BACKUP_DEST=str(backup), RESTIC_PASSWORD="fixture", RESTIC_IMAGE="fixture",
                       PI_STATIC_IP="192.0.2.15", MAC_BACKUP_KEEP_PREVIOUS="1", RESTIC_AUTO_DRILL_INTERVAL_SEC="0")
            # Replace transport only. The pull, repository check and drill run the real programs.
            for name, body in {
                "docker": "exit 1",
                "date": 'if [[ "$1" == "+%Y%m%d-%H%M%S" ]]; then echo "$STAMP_FIXTURE"; else exec /bin/date "$@"; fi',
                "ssh": """
case "${!#}" in
    'test -f '*) exit 1 ;;
    'python3 - '*)
        [[ "$MARKER_FAIL" != 1 ]] || exit 1
        stamp="${!#}"; stamp="${stamp#python3 - }"
        sed 's|/var/lib/pi-gateway|.|g' | python3 - "${stamp//\\'/}" ;;
    sudo*) [[ "$DRILL_MARKER_FAIL" != 1 ]] || exit 1 ;;
    true) exit 0 ;;
    *) exit 99 ;;
esac""",
                "rsync": 'case "${!#}" in */restic/) cp -R "$HOME/pi-repo/." "${!#}" ;; */config/) exit 0 ;; *) exit 99 ;; esac',
            }.items():
                tool = tools / name
                tool.write_text("#!/bin/bash\n" + body + "\n")
                tool.chmod(0o700)
            (source / "config/service.conf").write_text("fixture\n")
            (source / "compose/compose.yaml").write_text("services: {}\n")
            inventory = source / "gateway/network-intel.db"
            inventory.parent.mkdir()
            with closing(sqlite3.connect(inventory)) as db:
                db.executescript("CREATE TABLE devices(id); CREATE TABLE events(id); CREATE TABLE meta(id);")
            (source / "recovery/sqlite-manifest.txt").write_text(DATABASE + "\ngateway/network-intel.db\n")
            with closing(sqlite3.connect(source / DATABASE)) as db:
                db.executescript("CREATE TABLE Devices(id); CREATE TABLE Settings(id);")
            subprocess.run([RESTIC, "-r", repo, "init"], env=env, capture_output=True, check=True)
            previous = backup / ".restic-previous.20200101-000000"
            shutil.copytree(repo, previous)
            missing = source / "recovery/sqlite-missing-required.txt"
            missing.write_text("data/gatus/gatus.db\n")

            def snapshot():
                subprocess.run([RESTIC, "-r", repo, "backup", "backup"], cwd=source.parent,
                               env=env, capture_output=True, check=True, timeout=30)

            def pull(stamp, **flags):
                return subprocess.run(["bash", root / "scripts/mac/backup-pull.sh"], cwd=root,
                                      env={**env, **flags, "STAMP_FIXTURE": stamp}, capture_output=True, text=True, timeout=60)

            snapshot()
            shutil.copytree(repo, backup / "restic")
            failed = pull("20250101-000000")
            self.assertNotEqual(failed.returncode, 0)
            self.assertIn("Incomplete snapshot", failed.stderr)
            self.assertTrue(previous.is_dir())
            self.assertTrue((backup / ".last-restore-drill-failure").is_file())
            stamp = (root / "last-offsite-backup").stat().st_mtime
            self.assertLessEqual(stamp, (root / "last-offsite-pull").stat().st_mtime)
            missing.unlink()
            snapshot()
            failure = pull("20250102-000000", MARKER_FAIL="1")
            self.assertNotEqual(failure.returncode, 0)
            self.assertIn("freshness markers failed", failure.stdout)
            self.assertEqual(stamp, (root / "last-offsite-backup").stat().st_mtime)
            self.assertTrue(previous.is_dir())
            drill_failed = pull("20250103-000000", DRILL_MARKER_FAIL="1")
            self.assertNotEqual(drill_failed.returncode, 0)
            self.assertIn("Pi drill marker failed", drill_failed.stderr)
            self.assertFalse((backup / ".last-restore-drill").exists())
            self.assertTrue(previous.is_dir())
            (backup / ".last-restore-drill").write_text("previous successful drill\n")
            success = pull("20250104-000000", RESTIC_AUTO_DRILL_INTERVAL_SEC="2160000")
            self.assertEqual(success.returncode, 0, success.stdout + success.stderr)
            self.assertTrue((backup / ".last-restore-drill").is_file())
            self.assertEqual(len(list(backup.glob(".restic-previous.*"))), 1)
            self.assertFalse(previous.exists())

    def test_local_copy_restores_selected_snapshot_without_writing_markers_or_repo(self):
        with tempfile.TemporaryDirectory(prefix="restic-offline-test-") as directory:
            root = Path(directory).resolve()
            project = root / "project"
            scratch = root / "scratch"
            backup = root / "offsite"
            source = root / "source" / "backup"
            repo = backup / "restic"
            shim = root / "bin"
            for path in (project / "scripts/mac", project / "scripts/lib", scratch, backup, shim,
                         source / "config", source / "compose", source / "recovery", (source / DATABASE).parent):
                path.mkdir(parents=True, exist_ok=True)
            for name in ("mac/backup-restore-drill.sh", "lib/common.sh", "lib/env-file.sh",
                         "lib/unified-login.sh", "lib/images.sh", "lib/recovery-sqlite.py"):
                shutil.copy2(ROOT / "scripts" / name, project / "scripts" / name)
            contact = root / "network-called"
            for name in ("ssh", "docker"):
                tool = shim / name
                tool.write_text('#!/bin/bash\nprintf called >"$DRILL_NETWORK_TRAP"\nexit 1\n')
                tool.chmod(0o700)

            env = {key: value for key, value in os.environ.items()
                   if not key.startswith(("RESTIC_", "PI_", "DRILL_"))}
            env.update(RESTIC_PASSWORD="synthetic-test-password", MAC_BACKUP_DEST=str(backup),
                       TMPDIR=str(scratch), PATH=f"{shim}{os.pathsep}{env['PATH']}", HOME=str(root),
                       PI_STATIC_IP="192.0.2.15", DRILL_NETWORK_TRAP=str(contact))
            (source / "config/service.conf").write_text("fixture\n")
            (source / "compose/compose.yaml").write_text("services: {}\n")
            with closing(sqlite3.connect(source / DATABASE)) as connection, connection:
                connection.execute("CREATE TABLE Devices (name TEXT)")
                connection.execute("CREATE TABLE Settings (name TEXT)")
            (source / "recovery/sqlite-manifest.txt").write_text(DATABASE + "\n")

            def restic(*args):
                return subprocess.check_output([RESTIC, "-r", f"local:{repo}", "--no-cache", *args],
                                               cwd=source.parent, env=env, stderr=subprocess.PIPE, timeout=25)

            def drill(*options, **overrides):
                return subprocess.run(["bash", str(project / "scripts/mac/backup-restore-drill.sh"), "--offline", *options],
                                      env={**env, **overrides}, capture_output=True, text=True, timeout=45)

            def repository_hashes():
                return {path.relative_to(repo): hashlib.sha256(path.read_bytes()).digest()
                        for path in repo.rglob("*") if path.is_file()}

            markers = {backup / name: name.encode() for name in
                       (".last-success", ".last-restore-drill", ".last-restore-drill-failure")}
            for marker, content in markers.items():
                marker.write_bytes(content)
            marker_times = {path: path.stat().st_mtime_ns for path in markers}

            restic("init")
            restic("backup", "--host", "fixture", "backup")
            identifier = json.loads(restic("snapshots", "--json", "latest"))[0]["id"]
            healthy = repository_hashes()
            valid = drill("--json")
            self.assertEqual(valid.returncode, 0, valid.stderr)
            report = json.loads(valid.stdout)
            self.assertEqual(set(report), {"version", "snapshot", "snapshotTime", "verifiedAt", "restoreBytesEstimate",
                                           "elapsedSeconds", "sqliteManifestPresent"})
            self.assertEqual(report["version"], 1)
            self.assertEqual(report["snapshot"], identifier)
            self.assertTrue(report["sqliteManifestPresent"])
            self.assertGreater(report["restoreBytesEstimate"], 0)
            self.assertEqual(repository_hashes(), healthy)

            missing = source / "recovery/sqlite-missing-required.txt"
            missing.write_text("data/gatus/gatus.db\n")
            restic("backup", "--host", "fixture", "backup")
            partial = drill("--json")
            self.assertNotEqual(partial.returncode, 0)
            self.assertIn("Incomplete snapshot", partial.stderr)
            self.assertEqual(partial.stdout, "")
            (source / "compose/compose.yaml").rename(source / "compose/other.txt")
            restic("backup", "--host", "fixture", "backup")
            invalid = drill("--json")
            self.assertNotEqual(invalid.returncode, 0)
            self.assertIn("compose tanimi", invalid.stderr)

            for pack in (repo / "data").glob("*/*"):
                if pack.is_file():
                    pack.unlink()
            incomplete = repository_hashes()
            bad = drill("--json", RESTIC_DRILL_SUBSET=identifier[:8])
            self.assertNotEqual(bad.returncode, 0)
            self.assertEqual(bad.stdout, "")
            self.assertEqual(repository_hashes(), incomplete)

            nested_scratch = drill(TMPDIR=str(backup))
            self.assertNotEqual(nested_scratch.returncode, 0)
            self.assertIn("temporary directory must be outside the backup", nested_scratch.stderr)
            self.assertFalse(contact.exists())
            self.assertEqual(list(scratch.iterdir()), [])
            for path, content in markers.items():
                self.assertEqual(path.read_bytes(), content)
                self.assertEqual(path.stat().st_mtime_ns, marker_times[path])
