import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
RESTIC = shutil.which("restic")
REALPATH = shutil.which("grealpath") or shutil.which("realpath")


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
