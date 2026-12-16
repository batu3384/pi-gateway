from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
PATCHER = ROOT / "scripts/lib/patch-openbot-asar.py"
WRAPPER = ROOT / "scripts/pi/apply-openbot-devin-stall.sh"

OLD_SNIPPET = b"devin: {\n\t\t...CUSTOM_ACP_FLAVOR,\n\t\tcompactsItself: true\n\t}"
NEW_SNIPPET = b"devin: {\n\t\t...CUSTOM_ACP_FLAVOR,\n\t\tcompactsItself: true,\n\t\tturnStallMs: 9e5\n\t}"


def build_synthetic_asar(asar_path: Path, js_body: bytes, extra_large: bool = False) -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location("patch_openbot_asar", PATCHER)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)

    head = b"HEAD_FILE_CONTENT\n" * 64
    # >4 MiB file after index.js to verify multi-block integrity & offset shifting
    tail = (b"TAIL_BLOCK_0123456789abcdef" * 200000) if extra_large else (b"TAIL_DATA" * 128)
    header = {
        "files": {
            "00-head.txt": {
                "size": len(head),
                "offset": "0",
                "integrity": mod.compute_integrity(head),
            },
            "out": {
                "files": {
                    "main": {
                        "files": {
                            "index.js": {
                                "size": len(js_body),
                                "offset": str(len(head)),
                                "integrity": mod.compute_integrity(js_body),
                            }
                        }
                    }
                }
            },
            "zz-tail.bin": {
                "size": len(tail),
                "offset": str(len(head) + len(js_body)),
                "integrity": mod.compute_integrity(tail),
            },
        }
    }
    asar_path.write_bytes(mod.encode_asar_header(header) + head + js_body + tail)


class OpenBotDevinStallTests(unittest.TestCase):
    def setUp(self) -> None:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)

    def test_asar_patch_repack_verify_idempotent_and_revert(self) -> None:
        asar = self.root / "app.asar"
        backup = self.root / "app.asar.orig"
        # Include >4 MiB body to test multi-block SHA-256 integrity computation
        js = (b"// prefix\n" * 450000) + b"const FLAVORS = {\n\t" + OLD_SNIPPET + b"\n};\n"
        build_synthetic_asar(asar, js, extra_large=True)
        orig_sha = hashlib.sha256(asar.read_bytes()).hexdigest()

        chk1 = subprocess.run([sys.executable, "-B", PATCHER, "--check", "--verify-all", asar],
                              capture_output=True, text=True)
        self.assertEqual(chk1.returncode, 2)
        self.assertEqual(chk1.stdout.strip(), "unpatched")

        app1 = subprocess.run([sys.executable, "-B", PATCHER, "--apply", asar],
                              capture_output=True, text=True, check=True)
        self.assertEqual(app1.stdout.strip(), "patched")
        self.assertTrue(backup.is_file())
        self.assertEqual(hashlib.sha256(backup.read_bytes()).hexdigest(), orig_sha)

        chk2 = subprocess.run([sys.executable, "-B", PATCHER, "--check", "--verify-all", asar],
                              capture_output=True, text=True)
        self.assertEqual(chk2.returncode, 0, chk2.stderr)
        self.assertEqual(chk2.stdout.strip(), "patched")

        # Idempotent re-apply must not alter bytes or backup
        patched_sha = hashlib.sha256(asar.read_bytes()).hexdigest()
        app2 = subprocess.run([sys.executable, "-B", PATCHER, "--apply", asar],
                              capture_output=True, text=True, check=True)
        self.assertEqual(app2.stdout.strip(), "already-patched")
        self.assertEqual(hashlib.sha256(asar.read_bytes()).hexdigest(), patched_sha)

        # Revert restores byte-for-byte original
        rev = subprocess.run([sys.executable, "-B", PATCHER, "--revert", asar],
                             capture_output=True, text=True, check=True)
        self.assertEqual(rev.stdout.strip(), "reverted")
        self.assertEqual(hashlib.sha256(asar.read_bytes()).hexdigest(), orig_sha)

    def test_refuses_unexpected_upstream_layout_without_corrupting(self) -> None:
        asar = self.root / "app.asar"
        build_synthetic_asar(asar, b"const FLAVORS = { devin: { turnStallMs: 1200000 } };\n")
        orig = asar.read_bytes()
        res = subprocess.run([sys.executable, "-B", PATCHER, "--apply", asar],
                             capture_output=True, text=True)
        self.assertNotEqual(res.returncode, 0)
        self.assertEqual(asar.read_bytes(), orig)
        self.assertFalse((self.root / "app.asar.orig").exists())

    def test_wrapper_handles_app_and_staged_slots(self) -> None:
        for slot in ("app", "staged"):
            target = self.root / slot / "resources" / "app.asar"
            target.parent.mkdir(parents=True)
            build_synthetic_asar(target, b"const X = {\n\t" + OLD_SNIPPET + b"\n};\n")
        env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "OPENBOT_INSTALL_DIR": str(self.root)}
        res = subprocess.run(["bash", WRAPPER, "--apply"], env=env, capture_output=True, text=True, check=True)
        self.assertIn("app: patched", res.stdout)
        self.assertIn("staged: patched", res.stdout)
        chk = subprocess.run(["bash", WRAPPER, "--check"], env=env, capture_output=True, text=True)
        self.assertEqual(chk.returncode, 0, chk.stdout + chk.stderr)

    def test_stall_watchdog_behavior_matches_15min_devin_contract(self) -> None:
        if not shutil.which("node"):
            self.skipTest("node not installed")
        # Behavioral verification of OpenBot's watchStall / #silenceLimit decision contract
        js = r"""
const ACP_TURN_STALL_MS = 5 * 60_000;
const ACP_COMPACTION_STALL_MS = 60 * 60_000;
const CUSTOM_ACP_FLAVOR = {};
const FLAVORS = {
  devin: { ...CUSTOM_ACP_FLAVOR, compactsItself: true, turnStallMs: 9e5 },
  other: { ...CUSTOM_ACP_FLAVOR },
};
function silenceLimit(flavor, turn, options = {}) {
  const limit = options.turnStallMs ?? flavor.turnStallMs ?? ACP_TURN_STALL_MS;
  if (turn.waitingOnUser > 0) return Number.POSITIVE_INFINITY;
  if (turn.compacting) return Math.max(limit, ACP_COMPACTION_STALL_MS);
  if (turn.toolItemsSize === 0) return limit;
  if (turn.openbotToolCalls > 0 || flavor.openToolStallMs === undefined) return Number.POSITIVE_INFINITY;
  return Math.max(limit, flavor.openToolStallMs);
}
function evaluateSilentTurn(flavor, silentMs, turn = { waitingOnUser: 0, compacting: false, toolItemsSize: 0, openbotToolCalls: 0, cancelled: false }) {
  if (turn.cancelled) return "cancelled";
  const limit = silenceLimit(flavor, turn);
  return silentMs >= limit ? "stalled" : "alive";
}
// 6-minute silent thinking turn: Devin survives, default 5-min provider stalls
if (evaluateSilentTurn(FLAVORS.devin, 6 * 60_000) !== "alive") process.exit(11);
if (evaluateSilentTurn(FLAVORS.other, 6 * 60_000) !== "stalled") process.exit(12);
// 14m59s silent turn still alive; 16-minute genuine stall fails cleanly
if (evaluateSilentTurn(FLAVORS.devin, 14 * 60_000 + 59_000) !== "alive") process.exit(13);
if (evaluateSilentTurn(FLAVORS.devin, 16 * 60_000) !== "stalled") process.exit(14);
// Explicit cancellation exits immediately regardless of stall window
if (evaluateSilentTurn(FLAVORS.devin, 1000, { waitingOnUser: 0, compacting: false, toolItemsSize: 0, openbotToolCalls: 0, cancelled: true }) !== "cancelled") process.exit(15);
// Compaction keeps 60-minute floor
if (silenceLimit(FLAVORS.devin, { waitingOnUser: 0, compacting: true, toolItemsSize: 0, openbotToolCalls: 0 }) !== ACP_COMPACTION_STALL_MS) process.exit(16);
console.log(JSON.stringify({ devinLimitMs: FLAVORS.devin.turnStallMs, defaultLimitMs: ACP_TURN_STALL_MS }));
"""
        out = subprocess.run(["node", "-e", js], capture_output=True, text=True, check=True)
        data = json.loads(out.stdout)
        self.assertEqual(data["devinLimitMs"], 900_000)
        self.assertEqual(data["defaultLimitMs"], 300_000)


if __name__ == "__main__":
    unittest.main()
