import base64
import http.client
import os
from pathlib import Path
import re
import runpy
import socket
import ssl
import subprocess
import tempfile
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]
POLICY = runpy.run_path(str(ROOT / "scripts/lib/caddy-prometheus-probes.py"))


class CaddyPrometheusProbesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.account = Path(tmp.name) / POLICY["ACCOUNT_FILE"]
        self.config = (
            (ROOT / "config/caddy/Caddyfile.tls.template").read_text()
            .replace("__LAN_DOMAIN__", "home")
            .replace("__CADDY_BASIC_AUTH__", "basic_auth {\n\tadmin fixture-hash\n  }")
        )

    def test_missing_account_preserves_config(self):
        self.assertEqual(POLICY["add_probe_policy"](self.config, self.account), self.config)

    def test_disabled_sites_skip_only_their_own_probe_policy(self):
        self.account.write_text("$2a$14$" + "X" * 53)
        self.account.chmod(0o600)
        config = POLICY["filter_panel_sites"](self.config, "home", {})
        result = POLICY["add_probe_policy"](config, self.account)
        self.assertEqual(result.count("prometheus $"), 3)
        self.assertNotIn("dozzle:8080", result)
        self.assertNotIn("grafana:3000", result)
        self.assertIn("host status.home", result)
        with self.assertRaises(ValueError):
            POLICY["add_probe_policy"](config.replace("status.home", "wrong.home"), self.account)
        with self.assertRaises(ValueError):
            POLICY["add_probe_policy"](self.config + "\n# Disabled panel: logs.home\n", self.account)

    def test_only_exact_https_routes_receive_the_account(self):
        self.account.write_text("$2a$14$" + "X" * 53)
        self.account.chmod(0o600)
        result = POLICY["add_probe_policy"](self.config, self.account)
        self.assertEqual(result.count("prometheus $"), 5)
        for host, (path, methods) in POLICY["PROBES"].items():
            self.assertIn(f"host {host}\n    method {methods}\n    path {path}\n", result)
            self.assertIn(f"not {{\n      host {host}\n      method {methods}\n      path {path}\n", result)
        self.assertNotIn("host panel.home", result)
        self.assertNotIn("host devices.home", result)
        first_auth = result.split("basic_auth {", 1)[1].split("}", 1)[0].strip()
        self.assertEqual(first_auth, "admin fixture-hash")
        original_format = self.config.replace("admin fixture-hash\n  }", "admin fixture-hash\n}")
        self.assertEqual(POLICY["add_probe_policy"](original_format, self.account), result)
        with self.assertRaises(ValueError):
            POLICY["add_probe_policy"](result, self.account)

    def test_unsafe_or_incomplete_input_fails_closed(self):
        self.account.write_text("$2a$14$" + "X" * 53)
        self.account.chmod(0o644)
        with self.assertRaises(ValueError):
            POLICY["add_probe_policy"](self.config, self.account)
        self.account.chmod(0o600)
        with self.assertRaises(ValueError):
            POLICY["add_probe_policy"](self.config.replace("logs.home", "unverified.home"), self.account)
        with self.assertRaises(ValueError):
            POLICY["add_probe_policy"](self.config.replace("  tls ", "  # tls "), self.account)

    @unittest.skipUnless(os.environ.get("CADDY_TEST_BIN"), "Requires a local Caddy binary")
    def test_live_caddy_allows_only_the_five_probe_routes(self):
        caddy = os.environ["CADDY_TEST_BIN"]
        root = self.account.parent
        cert, key = root / "cert.pem", root / "key.pem"

        def port():
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                return sock.getsockname()[1]

        def verifier(password):
            return subprocess.check_output([caddy, "hash-password", "--plaintext", password],
                                           text=True, timeout=10).strip()

        https, upstream = port(), port()
        while https == upstream:
            upstream = port()
        subprocess.run([
            "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
            "-subj", "/CN=gateway.home", "-addext",
            "subjectAltName=" + ",".join(f"DNS:{host}" for host in (*POLICY["PROBES"], "panel.home", "devices.home")),
            "-keyout", str(key), "-out", str(cert),
        ], check=True, capture_output=True, timeout=10)
        self.account.write_text(verifier("observer-fixture"))
        self.account.chmod(0o600)
        text = POLICY["add_probe_policy"](self.config.replace("fixture-hash", verifier("admin-fixture")), self.account)
        text = re.sub(r"(?m)^([a-z.]+\.home(?:, [a-z.]+\.home)?) \{$",
                      lambda match: ", ".join(f"https://{host}:{https}" for host in match[1].split(", ")) + " {\n  bind 127.0.0.1", text)
        text = re.sub(r"(?m)^  tls .*", f'  tls "{cert}" "{key}"', text)
        text = re.sub(r"reverse_proxy \S+", f"reverse_proxy 127.0.0.1:{upstream}", text)
        config = root / "Caddyfile"
        config.write_text("{\n  admin off\n  auto_https disable_redirects\n  persist_config off\n}\n"
                          + text + f'\nhttp://127.0.0.1:{upstream} {{\n  bind 127.0.0.1\n  respond "fixture" 200\n}}\n')
        env = {**os.environ, "XDG_CONFIG_HOME": str(root), "XDG_DATA_HOME": str(root)}
        server = subprocess.Popen([caddy, "run", "--config", str(config), "--adapter", "caddyfile"],
                                  cwd=root, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        context = ssl.create_default_context(cafile=str(cert))

        def request(host, path, method, account=None):
            with socket.create_connection(("127.0.0.1", https), timeout=2) as connection:
                with context.wrap_socket(connection, server_hostname=host) as secured:
                    headers = [f"{method} {path} HTTP/1.1", f"Host: {host}:{https}", "Connection: close"]
                    if account:
                        headers.append("Authorization: Basic " + base64.b64encode(account.encode()).decode())
                    secured.sendall(("\r\n".join(headers) + "\r\n\r\n").encode())
                    with http.client.HTTPResponse(secured, method=method) as response:
                        response.begin()
                        return str(response.status)

        try:
            deadline = time.monotonic() + 5
            while True:
                try:
                    request("gateway.home", "/", "HEAD")
                    break
                except ConnectionRefusedError:
                    self.assertIsNone(server.poll(), "Caddy failed to load the prepared policy")
                    self.assertLess(time.monotonic(), deadline, "Caddy did not answer on loopback")
                    time.sleep(0.05)
            observer = "prometheus:observer-fixture"
            for host, (path, methods) in POLICY["PROBES"].items():
                for method in methods.split():
                    with self.subTest(host=host, path=path, method=method):
                        self.assertEqual(request(host, path, method, observer), "200")
                        self.assertEqual(request(host, path, method), "401")
                self.assertEqual(request(host, path, "POST", observer), "401")
            self.assertEqual(request("gateway.home", "/outside", "HEAD", observer), "401")
            self.assertEqual(request("panel.home", "/", "HEAD", observer), "401")
            self.assertEqual(request("panel.home", "/", "HEAD", "admin:admin-fixture"), "200")
        finally:
            if server.poll() is None:
                server.terminate()
            try:
                server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait(timeout=2)
