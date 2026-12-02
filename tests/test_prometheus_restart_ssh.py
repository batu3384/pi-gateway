import importlib.util
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch


FILE = Path(__file__).resolve().parents[1] / "scripts/lib/prometheus-restart-ssh.py"
SPEC = importlib.util.spec_from_file_location("prometheus_restart_ssh", FILE)
relay = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(relay)
PREVIEW = b'{"version":1,"action":"preview"}\n'


class RestartSSHTests(unittest.TestCase):
    def test_forced_command_requires_exact_name_and_rejects_extra_frames(self):
        def run(command, raw, *args):
            env = {**os.environ, "SSH_ORIGINAL_COMMAND": command}
            return subprocess.run([sys.executable, "-I", str(FILE), *args], input=raw, capture_output=True,
                                  env=env, timeout=3)

        for command, args in [("", []), ("id", []), ("prometheus-restart ", []),
                              ("prometheus-restart", ["other-path"])]:
            with self.subTest(command=command, args=args):
                result = run(command, PREVIEW, *args)
                self.assertEqual((result.returncode, result.stdout), (2, b""))
        for raw in [PREVIEW + PREVIEW, PREVIEW.rstrip(), b" " * 1024 + b"\n"]:
            result = run("prometheus-restart", raw)
            self.assertEqual((result.returncode, result.stdout),
                             (0, b'{"version":1,"error":"invalid_request"}\n'))

    def test_broker_dispatches_only_for_the_authorized_socket_peer_and_complete_frame(self):
        calls = []

        def respond(principal, raw):
            calls.append((principal, raw))
            return {"version": 1, "action": "preview"}

        for uid, raw, expected in [
            (1024, PREVIEW, b""),
            (0, PREVIEW, b""),
            (1025, PREVIEW + PREVIEW, b'{"version":1,"error":"invalid_request"}\n'),
            (1025, PREVIEW, b'{"version":1,"action":"preview"}\n'),
        ]:
            with self.subTest(uid=uid, raw=raw):
                client, broker = socket.socketpair()
                with client, broker, patch.object(relay, "peer_uid", return_value=uid):
                    client.sendall(raw)
                    client.shutdown(socket.SHUT_WR)
                    relay.serve_connection(broker, 1025, respond)
                    broker.shutdown(socket.SHUT_WR)
                    self.assertEqual(relay.receive_frame(client, 1), expected)
        self.assertEqual(calls, [("prometheus-restart", PREVIEW)])

    def test_complete_line_without_eof_times_out_without_dispatch(self):
        client, broker = socket.socketpair()
        with client, broker, patch.object(relay, "peer_uid", return_value=1025), \
                patch.object(relay, "INPUT_SECONDS", 0.05):
            client.sendall(PREVIEW)
            relay.serve_connection(broker, 1025, lambda *_: self.fail("Dispatch requires EOF"))

    def test_relay_never_sends_to_an_untrusted_broker_and_rejects_invalid_reply(self):
        for uid, reply, expected_request, expected_reply in [
            (1025, None, b"", b'{"version":1,"error":"unavailable"}\n'),
            (0, PREVIEW + PREVIEW, PREVIEW, b'{"version":1,"error":"unavailable"}\n'),
            (0, b'{"version":1,"action":"preview"}\n', PREVIEW, b'{"version":1,"action":"preview"}\n'),
        ]:
            with self.subTest(uid=uid, reply=reply), tempfile.TemporaryDirectory(prefix="prom-rst-", dir="/tmp") as tmp:
                path = str(Path(tmp) / "sock")
                requests = []
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
                    listener.bind(path)
                    listener.listen(1)
                    listener.settimeout(2)

                    def serve():
                        connection, _ = listener.accept()
                        with connection:
                            requests.append(relay.receive_frame(connection, 1))
                            if reply is not None:
                                connection.sendall(reply)

                    thread = threading.Thread(target=serve)
                    thread.start()
                    try:
                        with patch.object(relay, "peer_uid", return_value=uid):
                            self.assertEqual(relay.relay(PREVIEW, path), expected_reply)
                    finally:
                        thread.join(timeout=3)
                    self.assertFalse(thread.is_alive())
                    self.assertEqual(requests, [expected_request])

    @unittest.skipUnless(sys.platform == "linux", "Requires Linux SO_PEERCRED")
    def test_peer_uid_is_read_from_kernel(self):
        left, right = socket.socketpair()
        with left, right:
            self.assertEqual(relay.peer_uid(left), os.geteuid())
