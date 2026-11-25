"""ufw-reconcile.py against a fake ufw: no gap for kept rules, stale ones removed."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "lib" / "ufw-reconcile.py"

FAKE_UFW = textwrap.dedent('''\
    #!/usr/bin/env python3
    import json, os, shlex, sys
    db = os.environ["FAKE_UFW_DB"]
    state = json.load(open(db))
    args = sys.argv[1:]
    def save(): json.dump(state, open(db, "w"))
    if args[:2] == ["show", "added"]:
        print("Added user rules (see 'ufw status' for running firewall):")
        for spec, comment in state:
            print("ufw " + " ".join(shlex.quote(a) for a in spec) + f" comment '{comment}'")
    elif "delete" in args:
        i = args.index("delete"); spec = args[:i] + args[i + 1:]
        state[:] = [r for r in state if r[0] != spec]; save()
    else:
        i = args.index("comment"); spec, comment = args[:i], args[i + 1]
        for r in state:
            if r[0] == spec:
                r[1] = comment; break
        else:
            state.append([spec, comment])
        save()
''')


class UfwReconcileTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        (d / "ufw").write_text(FAKE_UFW)
        (d / "ufw").chmod(0o755)
        self.db = d / "rules.json"
        self.db.write_text(json.dumps([
            [["allow", "from", "192.168.1.0/24", "to", "any", "port", "53", "proto", "udp"], "pi-gateway dns"],
            [["allow", "from", "192.168.1.0/24", "to", "any", "port", "8080", "proto", "tcp"], "pi-gateway 8080"],
            [["route", "allow", "in", "on", "tailscale0", "to", "any", "port", "53"], "pi-gateway ts-subnet-dns-udp"],
            [["allow", "in", "on", "eth0", "from", "2a00::/64", "to", "any", "port", "53"], "pi-gateway dns6-gua"],
        ]))
        self.env = {**os.environ, "UFW_BIN": str(d / "ufw"), "FAKE_UFW_DB": str(self.db)}

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def run_mode(self, mode: str) -> None:
        subprocess.run([sys.executable, str(SCRIPT), mode], env=self.env, check=True, capture_output=True)

    def rules(self) -> dict[str, list[str]]:
        return {c: s for s, c in json.loads(self.db.read_text())}

    def test_mark_readd_sweep(self) -> None:
        self.run_mode("mark")
        marked = self.rules()
        self.assertEqual(len(marked), 4, "marking must never remove a rule")
        self.assertIn("pi-gateway dns6-gua", marked, "rules of other owners stay untouched")
        # setup-firewall.sh re-adds only the desired DNS rule
        subprocess.run([self.env["UFW_BIN"], "allow", "from", "192.168.1.0/24", "to", "any", "port", "53",
                        "proto", "udp", "comment", "pi-gateway dns"], env=self.env, check=True)
        self.run_mode("sweep")
        self.assertEqual(sorted(self.rules()), ["pi-gateway dns", "pi-gateway dns6-gua"])


if __name__ == "__main__":
    unittest.main()
