import os
from pathlib import Path
import runpy
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
ASSETS = runpy.run_path(str(ROOT / "scripts/lib/panel_assets.py"))


class PanelTests(unittest.TestCase):
    def test_assets_require_both_types_and_reject_html_fallback(self):
        html = b"""<link rel="stylesheet" href='css/bundle.css?v=1'>
                   <script src="//elsewhere.invalid/test.js"></script>
                   <script src='js/app.js'></script>"""
        calls = []

        def curl(args, **kwargs):
            url = args[-1]
            calls.append(url)
            if url.endswith(".js"):
                data = b"js\n200\ttext/javascript; charset=utf-8\t"
            elif ".css?" in url:
                data = b"css\n200\ttext/css\t"
            else:
                data = html + b"\n200\ttext/html\t"
            return subprocess.CompletedProcess(args, 0, stdout=data)

        with patch.dict(os.environ, {"ENABLE_GATUS": "false", "ENABLE_NETALERTX": "false"}, clear=True):
            with patch.object(subprocess, "run", side_effect=curl):
                ASSETS["probe"]("gateway.test", "192.0.2.1", False)
                self.assertIn("https://gateway.test/p/dns/js/app.js", calls)
                self.assertIn("https://gateway.test/p/dns/css/bundle.css?v=1", calls)
                self.assertTrue(all(url.startswith("https://gateway.test/") for url in calls))
                html = b"<script src='js/app.js'></script>"
                with self.assertRaisesRegex(ValueError, "Missing .css"):
                    ASSETS["probe"]("gateway.test", "192.0.2.1", False)
            with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess(
                    [], 0, stdout=b"<html/>\n200\ttext/html\t")):
                with self.assertRaises(ValueError):
                    ASSETS["request"]("gateway.test", "192.0.2.1", "443", "/app.js", {"text/javascript"})

    @unittest.skipUnless(shutil.which("envsubst"), "Requires gettext envsubst")
    def test_rendered_panels_follow_compose_profiles(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for relative in (
                "scripts/mac/render-config.sh", "scripts/lib/common.sh", "scripts/lib/env-file.sh",
                "scripts/lib/unified-login.sh", "scripts/lib/caddy-prometheus-probes.py",
                "config/caddy/Caddyfile.template", "config/caddy/Caddyfile.tls.template",
                "config/adguard/AdGuardHome.yaml.template", "config/adguard/filter-lists.json",
                "config/gatus/config.yaml.template", "config/glance/glance.yml.template",
                "host/dhcpcd/pi-gateway.conf.template",
            ):
                (root / relative).parent.mkdir(exist_ok=True, parents=True)
                shutil.copy2(ROOT / relative, root / relative)
            (root / "config/caddy/certs").mkdir()
            (root / "config/caddy/certs/home.pem").touch()
            (root / ".env").write_text(
                "AGH_ADMIN_USER=fixture\nAGH_ADMIN_PASSWORD=synthetic-test-password\n"
                "LAN_GATEWAY=192.0.2.1\nPI_STATIC_IP=192.0.2.2\nLAN_SUBNET_CIDR=192.0.2.0/24\n"
                "PI_IPV6_ULA=fd00::53\n"
            )
            htpasswd = root / "htpasswd"
            htpasswd.write_text("#!/bin/sh\ncat >/dev/null\necho fixture:fixture-hash\n")
            htpasswd.chmod(0o700)
            for tls, logs, charts in (("true", False, False), ("true", True, False),
                                      ("false", False, True), ("false", True, True)):
                env = dict(HOME=directory, PATH=f"{root}:{os.environ['PATH']}", CI="true", ENABLE_TLS=tls)
                if logs:
                    env["ENABLE_DOZZLE"] = "true"
                if charts:
                    env["ENABLE_GRAFANA"] = "true"
                subprocess.run(["bash", str(root / "scripts/mac/render-config.sh")], env=env,
                               capture_output=True, check=True, timeout=20)
                profiles = subprocess.check_output(
                    ["bash", "-c", 'source "$1"; compose_profiles', "bash", str(ROOT / "scripts/lib/compose-profiles.sh")],
                    env=env, text=True, timeout=5,
                ).splitlines()
                for name, upstream, expected in (("dozzle", "dozzle:8080", logs), ("grafana", "grafana:3000", charts)):
                    self.assertEqual(name in profiles, expected)
                    for path in ("caddy/Caddyfile", "glance/glance.yml", "gatus/config.yaml"):
                        text = (root / "config" / path).read_text()
                        self.assertEqual(upstream in text, expected, path)
                        self.assertIn("glance:8080" if path != "glance/glance.yml" else "gatus:8080", text)
