import importlib.util
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import re
import socket
import tempfile
import threading
import unittest
from unittest.mock import patch
from uuid import uuid4


FILE = Path(__file__).resolve().parents[1] / "scripts/lib/prometheus-restart-pilot.py"
SPEC = importlib.util.spec_from_file_location("prometheus_restart_pilot", FILE)
pilot = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(pilot)


class RestartPilotTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name)
        self.now = 1_000.0
        self.container = "a" * 64
        self.policy = {"operator": "rev1", "other": "rev1"}
        self.calls = []
        self.http_ready = True
        self.service = pilot.RestartPilot(self.directory, lambda: self.container, self.policy.get,
                                          self.calls.append, lambda _: self.http_ready, lambda: self.now)

    def test_authorization_and_preview_are_checked_without_any_mutation(self):
        operation = self.service.preview("operator")["id"]
        with self.assertRaisesRegex(pilot.Refused, "not_authorized"):
            self.service.confirm("observer", operation)
        with self.assertRaisesRegex(pilot.Refused, "unknown_operation"):
            self.service.confirm("other", operation)
        self.policy["operator"] = "rev2"
        with self.assertRaisesRegex(pilot.Refused, "stale_preview"):
            self.service.confirm("operator", operation)
        self.policy["operator"] = "rev1"
        self.container = "b" * 64
        with self.assertRaisesRegex(pilot.Refused, "target_changed"):
            self.service.confirm("operator", operation)
        self.container = "a" * 64
        self.now += 45
        self.assertEqual(self.service.status("operator", operation), "expired")
        with self.assertRaisesRegex(pilot.Refused, "stale_preview"):
            self.service.confirm("operator", operation)
        self.assertEqual(self.calls, [])

    def test_wire_contract_never_accepts_principal_role_target_or_command(self):
        def send(who, request):
            return self.service.respond(who, json.dumps(request).encode() + b"\n")

        preview = {"version": 1, "action": "preview"}
        self.assertEqual(send("observer", preview), {"version": 1, "error": "not_authorized"})
        for field, value in (("principal", "operator"), ("role", "maintenance"), ("container", self.container),
                             ("command", "restart"), ("confirmed", True)):
            self.assertEqual(send("operator", {**preview, field: value})["error"], "invalid_request")
        for raw in (b'{"version":1,"version":1,"action":"preview"}\n', b'{}\n{}\n', b" " * 1024 + b"\n",
                    b'{"version":true,"action":"preview"}\n', b'{"version":1,"action":"preview"}',
                    b'{\n"version":1,"action":"preview"}\n'):
            self.assertEqual(self.service.respond("operator", raw)["error"], "invalid_request")
        self.assertEqual(send("operator", {**preview, "version": 2})["error"], "unsupported_version")
        result = send("operator", preview)
        self.assertEqual(result["container"], self.container)
        confirm = {"version": 1, "action": "confirm", "id": result["id"]}
        self.assertEqual(send("other", confirm)["error"], "unknown_operation")
        self.assertEqual(send("operator", {**confirm, "name": "fixture"})["error"], "invalid_request")
        self.assertEqual(self.calls, [])
        self.assertEqual(send("operator", confirm)["status"], "verified")
        self.assertEqual(send("operator", confirm)["status"], "verified")
        self.assertEqual(self.calls, [self.container])

    def test_cancel_is_final_and_health_is_required_for_success(self):
        cancelled = self.service.preview("operator")["id"]
        self.assertEqual(self.service.cancel("operator", cancelled), "cancelled")
        self.assertEqual(self.service.confirm("operator", cancelled), "cancelled")
        self.assertEqual(self.calls, [])
        self.http_ready = False
        first = self.service.preview("operator")["id"]
        self.assertEqual(self.service.confirm("operator", first), "not_ready")
        self.http_ready = True
        second = self.service.preview("operator")["id"]
        self.assertEqual(self.service.confirm("operator", second), "verified")
        self.http_ready = False
        self.assertEqual(self.service.confirm("operator", second), "verified")
        self.assertEqual(self.calls, [self.container, self.container])

    def test_local_socket_reaches_durable_pilot_under_its_fixed_principal(self):
        spec = importlib.util.spec_from_file_location("restart_ssh", FILE.with_name("prometheus-restart-ssh.py"))
        gateway = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gateway)
        self.policy[gateway.ACCOUNT] = "fixture-policy"

        def request(action, **fields):
            payload = json.dumps({"version": 1, "action": action, **fields}).encode() + b"\n"
            client, broker = socket.socketpair()
            with client, broker, patch.object(gateway, "peer_uid", return_value=1025):
                client.sendall(payload)
                client.shutdown(socket.SHUT_WR)
                gateway.serve_connection(broker, 1025, self.service.respond)
                broker.shutdown(socket.SHUT_WR)
                return json.loads(gateway.receive_frame(client, 1))

        self.assertEqual(request("preview", principal="operator"), {"version": 1, "error": "invalid_request"})
        preview = request("preview")
        self.assertEqual((preview["status"], preview["container"]), ("preview", self.container))
        self.assertEqual(self.calls, [])
        operation = preview["id"]
        self.assertEqual(request("confirm", id=operation)["status"], "verified")
        self.assertEqual(request("confirm", id=operation)["status"], "verified")
        self.assertEqual(request("status", id=operation)["status"], "verified")
        self.assertEqual(self.calls, [self.container])

    @unittest.skipUnless(os.environ.get("PROMETHEUS_DOCKER_PILOT") == "1", "Requires disposable Linux systemd and Docker CI")
    def test_restarts_only_the_generated_fixture_and_verifies_http(self):
        if (os.uname().sysname != "Linux" or os.geteuid() != 0 or os.environ.get("GITHUB_ACTIONS") != "true"
                or os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted"):
            self.fail("The Docker fixture is confined to the disposable Linux CI runner")

        from restart_linux_fixture import POLICY, endpoint

        spec = importlib.util.spec_from_file_location("restart_broker", FILE.with_name("prometheus-restart-broker.py"))
        broker = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(broker)
        repository_compose = FILE.parents[2] / "compose/docker-compose.yml"
        image = re.search(r"(?m)^  gateway-state:\n    image: (nginx:[^@\s]+@sha256:[0-9a-f]{64})$",
                          repository_compose.read_text())
        self.assertIsNotNone(image, "Expected the pinned gateway-state image from Compose")
        project = f"prometheus-restart-ci-{uuid4().hex}"
        self.assertEqual(broker.docker("container", "ls", "--all", "--quiet",
                                      "--filter", "name=^/gateway-state$", timeout=5).strip(), b"",
                         "An existing gateway-state must never be used as the fixture")

        with tempfile.TemporaryDirectory(prefix="prometheus-docker-pilot-") as directory:
            root = Path(directory).resolve()
            working = root / "compose"
            working.mkdir()
            public = working / "public"
            public.mkdir(mode=0o755)
            (public / "state.json").write_text('{"ts":"fixture","storage_degraded":0}\n')
            (public / "state.json").chmod(0o644)
            config = working / "compose.json"
            config.write_text(json.dumps({"services": {"gateway-state": {
                "image": image[1], "container_name": "gateway-state",
                "volumes": ["./public:/usr/share/nginx/html:ro"],
            }}}))

            def authorize(revision, working_directory=working):
                candidate = POLICY.with_suffix(".new")
                candidate.write_text(json.dumps({"project": project, "workingDirectory": str(working_directory),
                                                 "revision": revision}))
                candidate.chmod(0o600)
                candidate.replace(POLICY)

            def compose(*args, timeout=25):
                return broker.docker("compose", "--project-name", project, "--project-directory", str(working),
                                     "--env-file", "/dev/null", "-f", str(config), *args, timeout=timeout)

            try:
                compose("up", "--detach", "--no-build", timeout=80)
                full_id = compose("ps", "--quiet", "gateway-state").decode().strip()
                self.assertRegex(full_id, r"\A[0-9a-f]{64}\Z")

                def started_at():
                    return broker.docker("container", "inspect", "--format={{.State.StartedAt}}", full_id, timeout=5)

                with endpoint() as ssh:
                    def request(action, **fields):
                        raw = json.dumps({"version": 1, "action": action, **fields}).encode() + b"\n"
                        response = ssh(payload=raw)
                        self.assertEqual(response.returncode, 0, response.stderr.decode(errors="replace"))
                        self.assertLessEqual(len(response.stdout), 1024)
                        return json.loads(response.stdout)

                    self.assertEqual(request("preview")["error"], "not_authorized")
                    authorize("wrong-directory", root / "other" / "compose")
                    self.assertEqual(request("preview")["error"], "unverified_target")
                    authorize("staging-1")
                    stale = request("preview")
                    self.assertEqual(stale.get("container"), full_id, stale)
                    before = started_at()
                    POLICY.unlink()
                    self.assertEqual(request("confirm", id=stale["id"])["error"], "not_authorized")
                    authorize("staging-2")
                    self.assertEqual(request("confirm", id=stale["id"])["error"], "stale_preview")
                    self.assertEqual(started_at(), before)

                    preview = request("preview")
                    self.assertEqual(preview.get("container"), full_id, preview)
                    self.assertEqual(request("confirm", id=preview["id"])["status"], "verified")
                    after = started_at()
                    self.assertNotEqual(before, after)
                    self.assertEqual(request("confirm", id=preview["id"])["status"], "verified")
                    self.assertEqual(request("status", id=preview["id"])["status"], "verified")
                    self.assertEqual(started_at(), after)

                    malformed = ssh(payload=b'{"version":1,"action":"preview"}\n{}\n')
                    self.assertEqual(malformed.returncode, 0, malformed.stderr.decode(errors="replace"))
                    self.assertEqual(json.loads(malformed.stdout)["error"], "invalid_request")
                    denied = ssh(remote="id")
                    self.assertEqual((denied.returncode, denied.stdout), (2, b""))
                    for settings, expected in [
                        ({"tty": "-tt", "remote": "id"}, b"PTY allocation request failed"),
                        ({"key": "different"}, b"Permission denied"),
                        ({"user": "root"}, b"Permission denied"),
                        ({"pins": "wrong_hosts"}, b"Host key verification failed"),
                    ]:
                        denied = ssh(**settings)
                        self.assertNotEqual(denied.returncode, 0)
                        self.assertIn(expected, denied.stderr)
                    denied = ssh("-N", "-o", "ExitOnForwardFailure=yes", "-R", "0:127.0.0.1:1", remote=None)
                    self.assertEqual(denied.returncode, 255)
                    self.assertIn(b"remote port forwarding failed", denied.stderr)
            finally:
                compose("down", "--timeout", "3", timeout=25)

    def test_duplicate_and_parallel_confirms_do_not_restart_twice(self):
        started, release = threading.Event(), threading.Event()
        outcome = []

        def restart(container):
            self.calls.append(container)
            started.set()
            if not release.wait(5):
                raise TimeoutError("fixture was not released")

        self.service.restart = restart
        first = self.service.preview("operator")["id"]
        second = self.service.preview("operator")["id"]
        thread = threading.Thread(target=lambda: outcome.append(self.service.confirm("operator", first)))
        thread.start()
        try:
            self.assertTrue(started.wait(5))
            self.assertEqual(self.service.confirm("operator", first), "running")
            self.assertEqual(self.service.confirm("operator", second), "superseded")
            self.assertEqual(self.service.cancel("operator", first), "running")
            with self.assertRaisesRegex(pilot.Refused, "busy"):
                self.service.preview("operator")
        finally:
            release.set()
            thread.join(5)
        self.assertEqual(outcome, ["verified"])
        self.assertEqual(self.service.confirm("operator", second), "superseded")
        self.assertEqual(self.calls, [self.container])

    def test_interrupted_execution_is_unknown_and_not_retried(self):
        def interrupted(container):
            self.calls.append(container)
            raise SystemExit(9)

        self.service.restart = interrupted
        first = self.service.preview("operator")["id"]
        with self.assertRaises(SystemExit):
            self.service.confirm("operator", first)
        recovered = pilot.RestartPilot(self.directory, lambda: self.container, self.policy.get,
                                       self.calls.append, lambda _: True, lambda: self.now)
        self.assertEqual(recovered.confirm("operator", first), "unknown")
        self.assertEqual(recovered.status("operator", first), "unknown")
        self.now += 2 * pilot.RETAIN_SECONDS
        second = recovered.preview("operator")["id"]
        with self.assertRaisesRegex(pilot.Refused, "reconciliation_required"):
            recovered.confirm("operator", second)
        self.assertEqual(self.calls, [self.container])

    def test_loopback_health_must_respond_after_restart(self):
        current = {"status": 200}

        class Health(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response_only(current["status"] if self.path == "/health" else 404)
                self.send_header("Content-Length", "0")
                self.end_headers()

        with HTTPServer(("127.0.0.1", 0), Health) as endpoint:
            thread = threading.Thread(target=endpoint.serve_forever)
            thread.start()

            def verify(_):
                connection = HTTPConnection("127.0.0.1", endpoint.server_port, timeout=2)
                try:
                    connection.request("GET", "/health")
                    with connection.getresponse() as reply:
                        return 200 <= reply.status < 300
                finally:
                    connection.close()

            self.service.verify = verify
            try:
                for after, expected in ((503, "not_ready"), (204, "verified")):
                    operation = self.service.preview("operator")["id"]
                    def restart(container):
                        self.calls.append(container)
                        current["status"] = after
                    self.service.restart = restart
                    self.assertEqual(self.service.confirm("operator", operation), expected)
            finally:
                endpoint.shutdown()
                thread.join(5)
        self.assertEqual(self.calls, [self.container, self.container])
