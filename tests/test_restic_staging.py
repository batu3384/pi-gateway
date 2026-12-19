from contextlib import closing
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
RESTIC = shutil.which("restic")
REALPATH = shutil.which("grealpath") or shutil.which("realpath")


class AuxiliaryBackupTests(unittest.TestCase):
    def test_failed_auxiliary_stage_never_falls_back_to_live_files_or_prunes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            lib, pi = root / "scripts/lib", root / "scripts/pi"
            lib.mkdir(parents=True)
            pi.mkdir()
            shutil.copy2(ROOT / "scripts/pi/restic-backup.sh", pi)
            shutil.copy2(ROOT / "scripts/lib/recovery-sqlite.py", lib)
            (lib / "stack-health.sh").write_text(
                "is_ssd_root_mode() { return 0; }\nroot_on_ssd() { return 0; }\n"
                "ensure_runtime_dir() { :; }\nssd_maintenance_lock() { :; }\n"
            )
            (lib / "env-file.sh").write_text("read_remote_dotenv() { :; }\n")
            (lib / "images.sh").write_text("")
            (lib / "notify.sh").write_text("notify_backup_fail() { :; }\nnotify_state_clear() { :; }\n")
            for name, body in {
                "systemctl": "exit 1",
                "timeout": 'shift; exec "$@"',
                "sudo": "exit 1",
                "chown": "exit 1",
                "docker": 'printf "%s\\n" "$@" >> "$REMOTE_DIR/args"',
            }.items():
                tool = root / name
                tool.write_text("#!/bin/sh\n" + body + "\n")
                tool.chmod(0o700)
            vault = root / "data/vaultwarden/db.sqlite3"
            vault.parent.mkdir(parents=True)
            with closing(sqlite3.connect(vault)) as db:
                db.executescript("CREATE TABLE users(id); CREATE TABLE ciphers(id);")
            grafana = root / "data/grafana/grafana.db"
            grafana.parent.mkdir()
            grafana.write_bytes(b"not a database")
            env = dict(PATH=f"{root}:{os.environ['PATH']}", REMOTE_DIR=str(root),
                       RESTIC_IMAGE="fixture", RESTIC_PASSWORD="fixture", PI_USER="root",
                       OPENBOT_DATA_ROOT=str(root / "native"), ENABLE_VAULTWARDEN="true",
                       ENABLE_GATUS="false", ENABLE_NETALERTX="false")
            for enabled in ("true", "false"):
                with self.subTest(enabled=enabled):
                    args = root / "args"
                    args.write_text("")
                    result = subprocess.run(["bash", str(pi / "restic-backup.sh")],
                                            env={**env, "ENABLE_GRAFANA": enabled},
                                            capture_output=True, text=True, timeout=20)
                    self.assertEqual(result.returncode, int(enabled == "true"), result.stderr)
                    argv = args.read_text().splitlines()
                    self.assertIn("backup", argv)
                    self.assertNotIn("forget", argv)
                    self.assertTrue(any(v.endswith(":/backup/data/vaultwarden/db.sqlite3:ro") for v in argv))
                    excludes = {val for opt, val in zip(argv, argv[1:]) if opt == "--exclude"}
                    self.assertNotIn("/backup/data/vaultwarden/db.sqlite3", excludes)
                    for suffix in ("", "-wal", "-shm", "-journal"):
                        self.assertIn("/backup/data/grafana/grafana.db" + suffix, excludes)


@unittest.skipUnless(RESTIC and REALPATH, "Requires restic and GNU realpath")
class ResticStagingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        probe = subprocess.run([REALPATH, "-m", "/"], capture_output=True, timeout=5)
        if probe.returncode != 0:
            raise unittest.SkipTest("Requires GNU realpath")

    def test_restore_verifies_contents_and_rejects_existing_and_repo_targets(self):
        with tempfile.TemporaryDirectory(prefix="restic-staging-") as directory:
            root = Path(directory).resolve()
            fixtures = root / "fixtures"
            fixtures.mkdir()
            repo = root / "repo"
            source = root / "source"
            source.mkdir()
            data = b"synthetic restore verification\n"
            (source / "sample.txt").write_bytes(data)
            (fixtures / "realpath").symlink_to(REALPATH)

            # Substitute only Docker's mounts; restic still opens and verifies a real local repo.
            docker = fixtures / "docker"
            docker.write_text(
                "#!/bin/bash\nset -euo pipefail\n"
                '[[ "$1" == run && "$2" == --rm && "$3" == --network && "$4" == none ]] || exit 12\n'
                "shift 6\n"
                '[[ "$1" == -v && "$2" == "$RESTIC_REPOSITORY:/repo:ro" ]] || exit 13\n'
                "shift 2\n"
                '[[ "$1" == -v && "$2" == *:/restore ]] || exit 14\n'
                'target="${2%:/restore}"\n'
                "shift 3\n"
                '[[ "$1 $2 $3 $4 $6 $7 $8" == "-r local:/repo --no-lock restore --target /restore --verify" ]] || exit 15\n'
                'exec "$TEST_RESTIC" -r "$RESTIC_REPOSITORY" --no-lock restore "$5" --target "$target" --verify\n'
            )
            docker.chmod(0o700)
            env = {key: value for key, value in os.environ.items() if not key.startswith("RESTIC_")}
            env.update({
                "REMOTE_DIR": str(root),
                "RESTIC_REPOSITORY": str(repo),
                "RESTIC_PASSWORD": "synthetic-test-password",
                "RESTIC_CACHE_DIR": str(root / "cache"),
                "TEST_RESTIC": RESTIC,
                "PATH": str(fixtures) + os.pathsep + env["PATH"],
                "PG_COMPOSE_FILE": str(ROOT / "compose/docker-compose.yml"),
            })

            def restic(*args):
                subprocess.run([RESTIC, "-r", str(repo), *args], env=env, check=True,
                               capture_output=True, timeout=20)

            def restore(path, snapshot="latest"):
                return subprocess.run(
                    ["bash", str(ROOT / "scripts/pi/restic-restore.sh"), "--snapshot", snapshot, "--target", str(path)],
                    env=env, capture_output=True, text=True, timeout=20,
                )

            restic("init")
            restic("backup", str(source))
            existing = root / "existing"
            existing.mkdir()
            alias = root / "alias"
            alias.symlink_to(repo, target_is_directory=True)
            for candidate in (existing, repo / "new", alias / "new"):
                result = restore(candidate)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("[restic-restore] ERROR", result.stderr)
                self.assertNotIn("restored snapshot", result.stdout)
            self.assertFalse((repo / "new").exists())
            self.assertEqual(list(existing.iterdir()), [])

            staged = root / "staged"
            result = restore(staged)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((staged / source.relative_to("/") / "sample.txt").read_bytes(), data)
            self.assertEqual(staged.stat().st_mode & 0o777, 0o700)
            missing = restore(root / "missing-snapshot", "0000000000000000")
            self.assertNotEqual(missing.returncode, 0)
            self.assertNotIn("restored snapshot", missing.stdout)
            restic("check", "--read-data")

            packs = sorted(path for path in (repo / "data").glob("*/*") if path.is_file())
            self.assertTrue(packs)
            displaced = root / "displaced"
            displaced.mkdir()
            for index, pack in enumerate(packs):
                pack.rename(displaced / str(index))
            incomplete = restore(root / "missing-packs")
            self.assertNotEqual(incomplete.returncode, 0)
            self.assertNotIn("restored snapshot", incomplete.stdout)
