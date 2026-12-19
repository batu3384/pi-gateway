import json
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
ASSETS = runpy.run_path(str(ROOT / "scripts/lib/panel_assets.py"))


class PanelTests(unittest.TestCase):
    def test_cleanup_scopes_to_project_and_keeps_inventory_for_rollback(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            (root / "compose").mkdir()
            docker = root / "docker"
            docker.write_text("""#!/bin/sh
if [ "$1" = ps ]; then
    [ "$4" = "label=com.docker.compose.project.working_dir=$REMOTE_DIR/compose" ] || exit 7
    printf '%s\\n' '1 grafana grafana' '2 dozzle dozzle' '3 docker-socket-proxy docker-socket-proxy' \\
        '4 netalertx netalertx' '5 openbot openbot' '6 grafana custom' '7 victoriametrics victoriametrics'
else
    echo "$*" >> "$REMOTE_DIR/actions"
    exit "${ACTION_RC:-0}"
fi
""")
            docker.chmod(0o700)
            env = dict(PATH=f"{root}:{os.environ['PATH']}", REMOTE_DIR=str(root))
            command = ["bash", "-ec", 'source "$1"; reconcile_disabled_panels', "check",
                       ROOT / "scripts/lib/compose-profiles.sh"]
            actions = root / "actions"
            for flags, expected in [
                ({}, ["stop 1", "rm 1", "stop 2", "rm 2", "stop 3", "rm 3", "stop 4"]),
                (dict(ENABLE_GRAFANA="true", ENABLE_DOZZLE="true", ENABLE_NETALERTX="false"), ["stop 4"]),
                (dict(ENABLE_GRAFANA="true", ENABLE_DOZZLE="true", ENABLE_NETALERTX="true"), []),
            ]:
                actions.write_text("")
                subprocess.run(command, env={**env, **flags}, check=True, capture_output=True, timeout=5)
                self.assertEqual(actions.read_text().splitlines(), expected)
            failed = subprocess.run(command, env={**env, "ACTION_RC": "1"}, capture_output=True, timeout=5)
            self.assertNotEqual(failed.returncode, 0)
            self.assertEqual(actions.read_text().splitlines(), ["stop 1"])

    def test_generated_acl_keeps_direct_ports_opt_in_and_profile_scoped(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            fake = root / "tailscale"
            fake.write_text("#!/bin/sh\nexit 99\n")
            fake.chmod(0o700)
            env = dict(REMOTE_DIR=directory, PATH=f"{root}:{os.environ['PATH']}",
                       TAILSCALE_ACL_OWNER="owner@example.com", LAN_SUBNET_CIDR="192.0.2.0/24",
                       ACL_TEMPLATE=str(ROOT / "config/tailscale/acl.hujson.example"))

            def render(**flags):
                result = subprocess.run(["bash", ROOT / "scripts/pi/setup-tailscale-acl.sh"],
                                        env={**env, **flags}, capture_output=True, timeout=10)
                result.check_returncode()
                text = (root / "config/tailscale/acl.hujson").read_text()
                acl = json.loads(re.sub(r"(?m)^\s*//.*$", "", text))
                return {int(v.split(":")[-1]) for v in acl["acls"][0]["dst"]}

            base = {22, 53, 80, 443}
            self.assertEqual(render(), base | {8444})
            self.assertEqual(render(TS_PANEL_DIRECT_PORTS="true", ENABLE_GATUS="false", ENABLE_NETALERTX="false",
                                    ENABLE_DOZZLE="true", DOZZLE_PORT="9091"), base | {3040, 8080, 9091, 8446})
            with self.assertRaises(subprocess.CalledProcessError):
                render(ENABLE_GRAFANA="true", GRAFANA_TS_PORT="8444")

    def test_restart_monitoring_reads_pi_flags_before_invoking_docker(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "compose").mkdir()
            docker = root / "docker"
            docker.write_text('#!/bin/sh\nprintf "%s\\n" "$*"\n')
            docker.chmod(0o700)
            env = dict(REMOTE_DIR=directory, PATH=f"{root}:{os.environ['PATH']}")
            for flags, expected in (("ENABLE_MONITORING=false", "disabled"),
                                    ("ENABLE_GRAFANA=true", "--profile grafana up -d victoriametrics node-exporter grafana"),
                                    ("ENABLE_GRAFANA=false", "--profile monitoring up -d victoriametrics node-exporter")):
                (root / ".env").write_text(flags + "\n")
                result = subprocess.check_output(["bash", ROOT / "scripts/pi/restart-monitoring-stack.sh"],
                                                 env=env, text=True, timeout=10)
                self.assertTrue(result.strip().endswith(expected), result)

    def test_assets_require_both_types_and_reject_html_fallback(self):
        html = b"""<link rel="stylesheet" href='css/bundle.css?v=1'>
                   <script src="//elsewhere.invalid/test.js"></script>
                   <script src='js/app.js'></script>"""
        calls = []

        def curl(args, **kwargs):
            url = args[-1]
            calls.append(url)
            if url.endswith(("/p/logs/", "/p/grafana/", "/p/devices/", "/p/status/")):
                data = b"disabled\n404\ttext/plain\t"
            elif url.endswith(".js"):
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
                self.assertIn("https://gateway.test/p/grafana/", calls)
                self.assertTrue(all(url.startswith("https://gateway.test/") for url in calls))
                html = b"<script src='js/app.js'></script>"
                with self.assertRaisesRegex(ValueError, "Missing .css"):
                    ASSETS["probe"]("gateway.test", "192.0.2.1", False)
            with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess(
                    [], 0, stdout=b"<html/>\n200\ttext/html\t")):
                with self.assertRaises(ValueError):
                    ASSETS["request"]("gateway.test", "192.0.2.1", "443", "/app.js", {"text/javascript"})
                with self.assertRaisesRegex(ValueError, "Disabled panel"):
                    ASSETS["request"]("gateway.test", "192.0.2.1", "443", "/p/logs/", (), disabled=True)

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
            invalid = subprocess.run(["bash", str(root / "scripts/mac/render-config.sh")],
                                     env=dict(HOME=directory, PATH=f"{root}:{os.environ['PATH']}", CI="true",
                                              ENABLE_MONITORING="false", ENABLE_GRAFANA="true"),
                                     capture_output=True, timeout=20)
            self.assertNotEqual(invalid.returncode, 0)
            self.assertIn(b"requires ENABLE_MONITORING=true", invalid.stdout + invalid.stderr)
            for tls, logs, charts in (("true", False, False), ("true", True, False),
                                      ("false", False, True), ("false", True, True)):
                env = dict(HOME=directory, PATH=f"{root}:{os.environ['PATH']}", CI="true", ENABLE_TLS=tls)
                if logs:
                    env["ENABLE_DOZZLE"] = "true"
                if charts:
                    env["ENABLE_GRAFANA"] = "true"
                if charts and not logs:
                    env["ENABLE_NETALERTX"] = "false"
                subprocess.run(["bash", str(root / "scripts/mac/render-config.sh")], env=env,
                               capture_output=True, check=True, timeout=20)
                profiles = subprocess.check_output(
                    ["bash", "-c", 'source "$1"; compose_profiles', "bash", str(ROOT / "scripts/lib/compose-profiles.sh")],
                    env=env, text=True, timeout=5,
                ).splitlines()
                if env.get("ENABLE_NETALERTX") == "false":
                    self.assertNotIn("netalert", profiles)
                    caddy = (root / "config/caddy/Caddyfile").read_text()
                    self.assertNotIn("devices.home {", caddy)
                    self.assertNotIn("host.docker.internal:20211", caddy)
                    self.assertNotIn("devices.home", (root / "config/glance/glance.yml").read_text())
                    self.assertNotIn("NetAlertX", (root / "config/gatus/config.yaml").read_text())
                for name, upstream, expected in (("dozzle", "dozzle:8080", logs), ("grafana", "grafana:3000", charts)):
                    self.assertEqual(name in profiles, expected)
                    for path in ("caddy/Caddyfile", "glance/glance.yml", "gatus/config.yaml"):
                        text = (root / "config" / path).read_text()
                        self.assertEqual(upstream in text, expected, path)
                        self.assertIn("glance:8080" if path != "glance/glance.yml" else "gatus:8080", text)
