import importlib.util
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import unittest
from unittest.mock import patch


FILE = Path(__file__).resolve().parents[1] / "scripts/lib/prometheus-restart-broker.py"
SPEC = importlib.util.spec_from_file_location("prometheus_restart_broker", FILE)
broker = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(broker)
ACCOUNT = "prometheus-restart"
CONTAINER = "a" * 64
STARTED = "2026-01-01T00:00:01.000000000Z"
NEXT_START = "2026-01-01T00:01:01.000000000Z"


class RestartBrokerTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.policy = root / "policy.json"
        self.state = root / "state"
        self.state.mkdir(mode=0o700)
        self.data = {"project": "fixture", "workingDirectory": "/test/compose", "revision": "first"}
        self.policy.write_text(json.dumps(self.data))
        self.policy.chmod(0o600)
        self.labels = {
            "com.docker.compose.project": "fixture",
            "com.docker.compose.project.working_dir": "/test/compose",
            "com.docker.compose.service": "gateway-state",
            "com.docker.compose.oneoff": "False",
        }
        self.networks = {"fixture_default": {"IPAddress": "172.18.0.2"}}
        self.container = CONTAINER
        self.started_at = STARTED
        self.advance_start = True
        self.inspections = 0
        self.on_inspect = lambda: None
        self.restarts = []
        self.probes = []
        self.ready = True

    def docker(self, *args, timeout):
        if args == ("container", "inspect", "--format", broker.INSPECT_FORMAT, "gateway-state"):
            self.inspections += 1
            self.on_inspect()
            fields = self.container, "/gateway-state", self.labels, True, self.started_at, self.networks
            return ("\n".join(map(json.dumps, fields)) + "\n").encode()
        self.assertEqual(args, ("container", "restart", "--time", "3", CONTAINER))
        self.restarts.append(args[-1])
        if self.advance_start:
            self.started_at = NEXT_START
        return b""

    def probe(self, address):
        self.probes.append(address)
        self.assertEqual(address, "172.18.0.2")
        return self.ready

    def request(self, action, **fields):
        data = json.dumps({"version": 1, "action": action, **fields}).encode() + b"\n"
        return broker.responder(self.state, self.policy, self.docker, self.probe)(ACCOUNT, data)

    def test_wrong_project_directory_service_oneoff_or_network_has_no_preview(self):
        for field, value in [
            ("com.docker.compose.project", "other"),
            ("com.docker.compose.project.working_dir", "/other/compose"),
            ("com.docker.compose.service", "unbound"),
            ("com.docker.compose.oneoff", "True"),
        ]:
            with self.subTest(field=field), patch.dict(self.labels, {field: value}):
                self.assertEqual(self.request("preview")["error"], "unverified_target")
        self.networks["fixture_default"]["IPAddress"] = "127.0.0.1"
        self.assertEqual(self.request("preview")["error"], "unverified_target")
        self.assertEqual(self.restarts, [])

    def test_unsafe_policy_or_revoked_policy_prevents_any_dispatch(self):
        self.policy.chmod(0o644)
        self.assertEqual(self.request("preview")["error"], "not_authorized")
        self.assertEqual(self.inspections, 0)
        self.policy.chmod(0o600)
        identifier = self.request("preview")["id"]
        self.policy.write_text(json.dumps({**self.data, "revision": "second"}))
        self.assertEqual(self.request("confirm", id=identifier)["error"], "stale_preview")
        self.assertEqual(self.restarts, [])

    def test_checks_target_and_policy_again_after_claim_before_docker_dispatch(self):
        for change in ("container", "policy"):
            with self.subTest(change=change):
                self.container = CONTAINER
                self.policy.write_text(json.dumps(self.data))
                identifier = self.request("preview")["id"]
                last_inspect = self.inspections + 2

                def change_on_final_inspect():
                    if self.inspections == last_inspect:
                        if change == "container":
                            self.container = "b" * 64
                        else:
                            self.policy.write_text(json.dumps({**self.data, "revision": "revoked"}))

                self.on_inspect = change_on_final_inspect
                self.assertEqual(self.request("confirm", id=identifier)["status"], "superseded")
                self.assertEqual(self.restarts, [])
                self.on_inspect = lambda: None

    def test_confirm_is_idempotent_and_needs_both_new_start_and_http(self):
        identifier = self.request("preview")["id"]
        self.assertEqual(self.request("confirm", id=identifier)["status"], "verified")
        self.assertEqual(self.request("confirm", id=identifier)["status"], "verified")
        self.assertEqual(self.probes, ["172.18.0.2"])
        self.assertEqual(self.restarts, [CONTAINER])

        for changed_start, expected_probes in [(False, []), (True, ["172.18.0.2"])]:
            with self.subTest(changed_start=changed_start):
                self.started_at = STARTED
                self.advance_start = changed_start
                self.ready = False
                self.probes.clear()
                identifier = self.request("preview")["id"]
                with patch.object(broker.time, "monotonic", side_effect=[0, 1, 7]):
                    self.assertEqual(self.request("confirm", id=identifier)["status"], "not_ready")
                self.assertEqual(self.probes, expected_probes)
        self.assertEqual(self.restarts, [CONTAINER] * 3)

    def test_docker_timeout_after_dispatch_stays_unknown_and_cannot_replay(self):
        identifier = self.request("preview")["id"]
        inspect = self.docker

        def timeout(*args, **kwargs):
            if args[:2] == ("container", "restart"):
                self.restarts.append(args[-1])
                raise subprocess.TimeoutExpired(args, 8)
            return inspect(*args, **kwargs)

        self.docker = timeout
        self.assertEqual(self.request("confirm", id=identifier)["status"], "unknown")
        self.assertEqual(self.request("confirm", id=identifier)["status"], "unknown")
        self.assertEqual(self.restarts, [CONTAINER])

    def test_readiness_uses_real_http_and_rejects_redirect_wrong_body_or_failure(self):
        calls = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                calls.append(self.path)
                status, content_type, body = self.server.reply
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_):
                return

        with HTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                valid = b'{"ts":"fixture","storage_degraded":0}'
                for reply, expected in [
                    ((200, "application/json", valid), True),
                    ((302, "application/json", valid), False),
                    ((503, "application/json", valid), False),
                    ((200, "text/html", valid), False),
                    ((200, "application/json", b"{}"), False),
                ]:
                    server.reply = reply
                    self.assertIs(broker.GatewayState.http_ready("127.0.0.1", server.server_port), expected)
            finally:
                server.shutdown()
                thread.join(timeout=2)
        self.assertEqual(calls, ["/state.json"] * 5)
