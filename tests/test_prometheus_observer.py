import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/lib/prometheus-observer.py"
SPEC = importlib.util.spec_from_file_location("prometheus_observer", SCRIPT)
observer = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(observer)


class PrometheusObserverTests(unittest.TestCase):
    def test_cli_advertises_only_read_operations(self):
        result = subprocess.run(
            [sys.executable, str(SCRIPT)],
            input=b'{"version":1,"operation":"capabilities"}\n',
            capture_output=True, check=True, timeout=5,
            env={**os.environ, "SSH_ORIGINAL_COMMAND": "not-a-protocol-request"},
        )
        self.assertEqual(json.loads(result.stdout), {
            "version": 1, "operation": "capabilities",
            "operations": ["capabilities", "host.health"], "readOnly": True,
        })

    def test_forced_entrypoint_declines_shell_and_unexpected_commands(self):
        for command in ("", "host.health", "prometheus-observer other", "prometheus-observer"):
            result = subprocess.run(
                [sys.executable, "-I", str(SCRIPT), "--ssh"],
                input=b'{"version":1,"operation":"capabilities"}\n',
                capture_output=True, timeout=5, env={**os.environ, "SSH_ORIGINAL_COMMAND": command},
            )
            if command == "prometheus-observer":
                self.assertEqual(result.returncode, 0)
                self.assertTrue(json.loads(result.stdout)["readOnly"])
            else:
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, b"")

    def test_only_complete_v1_requests_can_read(self):
        def no_read(_):
            self.fail("Rejected request started a read")

        for raw, error in (
            (b'{"version":2,"operation":"host.health"}\n', "unsupported_version"),
            (b'{"version":1,"operation":"service.restart"}\n', "unsupported_operation"),
            (b'{"version":1,"operation":"host.health","role":"admin"}\n', "invalid_request"),
            (b'{"version":1,"version":1,"operation":"host.health"}\n', "invalid_request"),
            (b'{"version":true,"operation":"host.health"}\n', "invalid_request"),
            (b'{"version":1,"operation":"host.health"}', "invalid_request"),
            (b"\xff\n", "invalid_request"),
            (b"x" * 1025, "request_too_large"),
        ):
            with self.subTest(raw=raw[:80]):
                self.assertEqual(observer.respond(raw, no_read), {"version": 1, "error": error})

    def test_host_sample_is_typed_and_does_not_include_unrequested_proc_data(self):
        inputs = {
            "uptime": "123.45 100.0\n",
            "loadavg": "0.17 0.05 0.04 2/234 42\n",
            "meminfo": "MemTotal: 4096 kB\nMemAvailable: 1024 kB\nOther: 19 kB\n",
        }
        result = observer.respond(b'{"version":1,"operation":"host.health"}\n', inputs.__getitem__)
        self.assertEqual(result["source"], "linux.procfs")
        self.assertRegex(result["sampledAt"], r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")
        self.assertEqual(result["sample"], {
            "uptimeSeconds": 123, "load1": 0.17,
            "memory": {"totalBytes": 4194304, "availableBytes": 1048576},
        })

    def test_missing_invalid_and_out_of_range_metrics_are_null(self):
        def incomplete(name):
            if name == "uptime":
                raise PermissionError
            if name == "loadavg":
                return "nan"
            return "MemTotal: 1024 kB\nMemAvailable: 2048 kB\n"

        result = observer.respond(b'{"version":1,"operation":"host.health"}\n', incomplete)
        self.assertEqual(result["sample"], {"uptimeSeconds": None, "load1": None, "memory": None})


if __name__ == "__main__":
    unittest.main()
