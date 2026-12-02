import importlib.util
import http.client
import os
from pathlib import Path
import socket
import ssl
import subprocess
import tempfile
import time
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/lib/caddy-tls-transaction.py"
SPEC = importlib.util.spec_from_file_location("caddy_tls_transaction", SCRIPT)
tls = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(tls)


class CaddyTLSTransactionTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        for name in ("before", "after"):
            release = self.root / "releases" / name
            release.mkdir(parents=True)
            (release / "Caddyfile").write_text(name)
        self.active = self.root / "active"
        self.active.symlink_to("releases/before")
        self.live = "before"
        self.reloads = []
        self.tls = tls.CaddyTLS(self.root, lambda _: None, self.reload, self.verify)

    def reload(self, path):
        self.live = path.read_text()
        self.reloads.append(self.live)

    def verify(self, release):
        self.assertEqual(self.live, release.name)

    def test_success_changes_disk_and_runtime_together(self):
        self.assertTrue(self.tls.activate("after"))
        self.assertEqual(self.active.readlink(), Path("releases/after"))
        self.assertEqual(self.reloads, ["after"])
        self.assertFalse(self.tls.journal.exists())
        self.assertFalse(self.tls.activate("after"))
        self.assertEqual(self.reloads, ["after"])

    def test_invalid_candidate_never_changes_active_release(self):
        def validate(path):
            if path.name == "after":
                raise ValueError("invalid certificate")
        self.tls.validate = validate
        with self.assertRaisesRegex(ValueError, "invalid certificate"):
            self.tls.activate("after")
        self.assertEqual(self.active.readlink(), Path("releases/before"))
        self.assertFalse(self.tls.journal.exists())
        self.assertEqual(self.reloads, [])

    def test_prepare_keeps_local_panels_and_uses_versioned_certificate_paths(self):
        config = "fixture.test {\n  tls /etc/caddy/certs/fixture.test.pem /etc/caddy/certs/fixture.test-key.pem\n}\n"
        local = (
            "# BEGIN DIRECT IP PANELS\nhttp://192.0.2.20 { respond 204 }\n# END DIRECT IP PANELS\n"
            "# BEGIN TAILSCALE PANEL fixture.example.test\nhttp://fixture.example.test:8088 { respond 204 }\n"
            "# END TAILSCALE PANEL fixture.example.test\n"
        )
        result = tls.prepare_release(self.root, "staging", "fixture.test", config, local, b"cert", b"key")
        self.assertEqual(self.active.readlink(), Path("releases/before"))
        self.assertEqual((result / "fixture.test.pem").read_bytes(), b"cert")
        self.assertEqual((result / "fixture.test-key.pem").stat().st_mode & 0o777, 0o600)
        rendered = (result / "Caddyfile").read_text()
        self.assertIn("tls /etc/caddy/tls-releases/releases/staging/fixture.test.pem ", rendered)
        self.assertNotIn("/etc/caddy/certs", rendered)
        for block in local.splitlines():
            self.assertIn(block, rendered.splitlines())
        self.assertFalse(list((self.root / "releases").glob(".pending-*")))
        for base, previous in (
            (config + local, ""), (config, local + local),
            (config, local.replace("# END TAILSCALE PANEL fixture.example.test", "# END TAILSCALE PANEL other.test")),
            (config.replace("-key.pem", "-external.pem"), local),
        ):
            with self.subTest(base=base, previous=previous), self.assertRaises(tls.TransactionError):
                tls.prepare_release(self.root, "rejected", "fixture.test", base, previous, b"cert", b"key")
            self.assertFalse((self.root / "releases" / "rejected").exists())


    @unittest.skipUnless(os.environ.get("CADDY_TEST_BIN"), "Requires a local Caddy binary")
    def test_real_caddy_validates_key_and_rolls_back_unhealthy_https(self):
        def open_port():
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                return sock.getsockname()[1]

        caddy = os.environ["CADDY_TEST_BIN"]
        with tempfile.TemporaryDirectory(prefix="caddy-loopback-") as directory:
            root = Path(directory)
            https, admin = open_port(), open_port()
            while https == admin:
                admin = open_port()
            for name, status in (("old", 200), ("good", 200), ("unhealthy", 503), ("wrong-key", 200)):
                release = root / "releases" / name
                release.mkdir(parents=True)
                subprocess.run([
                    "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                    "-subj", f"/CN={name}", "-addext", "subjectAltName=IP:127.0.0.1",
                    "-keyout", str(release / "key.pem"), "-out", str(release / "cert.pem"),
                ], check=True, capture_output=True, timeout=10)
                key = root / "releases/old/key.pem" if name == "wrong-key" else release / "key.pem"
                (release / "Caddyfile").write_text(
                    "{\n"
                    f"  admin 127.0.0.1:{admin}\n  auto_https disable_redirects\n"
                    "  persist_config off\n}\n"
                    f"https://127.0.0.1:{https} {{\n"
                    "  bind 127.0.0.1\n"
                    f'  tls "{release / "cert.pem"}" "{key}"\n'
                    f'  respond "{name}" {status}\n}}\n'
                )
            active = root / "active"
            active.symlink_to("releases/old")
            env = {**os.environ, "XDG_CONFIG_HOME": directory, "XDG_DATA_HOME": directory}

            def command(*args):
                subprocess.run([caddy, *args], env=env, cwd=root, check=True, capture_output=True, timeout=10)

            def validate(release):
                command("validate", "--config", str(release / "Caddyfile"), "--adapter", "caddyfile")

            def reload(config):
                command("reload", "--address", f"127.0.0.1:{admin}", "--config", str(config),
                        "--adapter", "caddyfile")

            def verify(release):
                cert = release / "cert.pem"
                context = ssl.create_default_context(cafile=str(cert))
                conn = http.client.HTTPSConnection("127.0.0.1", https, context=context, timeout=2)
                try:
                    conn.connect()
                    self.assertEqual(conn.sock.getpeercert(binary_form=True), ssl.PEM_cert_to_DER_cert(cert.read_text()))
                    conn.request("GET", "/")
                    response = conn.getresponse()
                    self.assertEqual((response.status, response.read()), (200, release.name.encode()))
                finally:
                    conn.close()

            process = subprocess.Popen(
                [caddy, "run", "--config", str(active / "Caddyfile"), "--adapter", "caddyfile"],
                cwd=root, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            try:
                deadline = time.monotonic() + 5
                while True:
                    try:
                        verify(root / "releases/old")
                        break
                    except ConnectionRefusedError:
                        if process.poll() is not None or time.monotonic() >= deadline:
                            raise
                        time.sleep(0.05)
                transaction = tls.CaddyTLS(root, validate, reload, verify)
                with self.assertRaises(subprocess.CalledProcessError):
                    transaction.activate("wrong-key")
                verify(root / "releases/old")
                self.assertTrue(transaction.activate("good"))
                with self.assertRaisesRegex(tls.TransactionError, "restored and verified"):
                    transaction.activate("unhealthy")
                self.assertEqual(active.readlink(), Path("releases/good"))
                verify(root / "releases/good")
            finally:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=2)

    def test_failed_reload_and_failed_postcondition_restore_old_release(self):
        for stage in ("reload", "verify"):
            with self.subTest(stage=stage):
                def reload(path):
                    self.reload(path)
                    if stage == "reload" and self.live == "after":
                        raise ValueError("reload failed")
                def verify(path):
                    self.verify(path)
                    if stage == "verify" and path.name == "after":
                        raise ValueError("probe failed")
                self.tls.reload, self.tls.verify = reload, verify
                with self.assertRaisesRegex(tls.TransactionError, "restored and verified"):
                    self.tls.activate("after")
                self.assertEqual(self.active.readlink(), Path("releases/before"))
                self.assertEqual(self.live, "before")
                self.assertFalse(self.tls.journal.exists())
        self.assertEqual(self.reloads, ["after", "before", "after", "before"])

    def test_recovery_after_interruption_and_retains_journal_if_restore_fails(self):
        self.tls.save_pending("releases/before", "releases/after")
        self.tls.set_active("releases/after")
        self.live = "after"
        with self.assertRaisesRegex(tls.TransactionError, "pending transaction"):
            self.tls.activate("before")

        def unavailable(_):
            raise OSError("service unavailable")
        self.tls.reload = unavailable
        with self.assertRaises(OSError):
            self.tls.recover()
        self.assertTrue(self.tls.journal.exists())
        self.assertEqual(self.active.readlink(), Path("releases/before"))
        self.tls.reload = self.reload
        self.assertTrue(self.tls.recover())
        self.assertEqual(self.live, "before")
        self.assertFalse(self.tls.recover())

    def test_rejects_release_symlink_and_path_traversal(self):
        (self.root / "releases" / "link").symlink_to("after")
        for name in ("../outside", "link"):
            with self.subTest(name=name), self.assertRaises(tls.TransactionError):
                self.tls.activate(name)
        self.assertEqual(self.reloads, [])
