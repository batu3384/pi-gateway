import subprocess
import unittest
from pathlib import Path


LIB = Path(__file__).resolve().parents[1] / "scripts/lib/unbound-dnssec.sh"


class UnboundDNSProbeTests(unittest.TestCase):
    def call(self, probe, response, exit_code=0):
        result = subprocess.run(
            ["bash", "-c", """
                set -euo pipefail
                source "$1"
                fixture=$3 rc=$4
                dig() { printf '%s\\n' "$fixture"; return "$rc"; }
                if [[ "$2" == dns_positive_a_ok ]]; then "$2" 127.0.0.1; else "$2" 5335; fi
            """, "probe", str(LIB), probe, response, str(exit_code)],
            text=True, capture_output=True, timeout=5,
        )
        self.assertEqual(result.stderr, "")
        return result.returncode

    @staticmethod
    def reply(status="NOERROR", flags="qr rd ra ad", records=("cloudflare.com. 40 IN A 104.16.132.229",)):
        return (
            f";; ->>HEADER<<- opcode: QUERY, status: {status}, id: 4217\n"
            f";; flags: {flags}; QUERY: 1, ANSWER: {len(records)}, AUTHORITY: 0, ADDITIONAL: 1\n"
            + "\n".join(records)
        )

    def test_positive_probe_rejects_dns_error_empty_alias_and_sinkhole(self):
        probe = "dns_positive_a_ok"
        self.assertEqual(self.call(probe, self.reply(flags="qr rd ra")), 0)
        for response in (
            self.reply("SERVFAIL", records=()),
            self.reply("NXDOMAIN", records=()),
            self.reply(records=()),
            self.reply(records=("cloudflare.com. 40 IN CNAME alias.example.com.",)),
            self.reply(records=("cloudflare.com. 40 IN A 0.0.0.0",)),
            self.reply(records=("cloudflare.com. 40 IN A 127.0.0.1",)),
            self.reply(records=("cloudflare.com. 40 IN A 104.16.132.256",)),
            self.reply(flags="qr tc rd ra ad"),
        ):
            with self.subTest(response=response):
                self.assertEqual(self.call(probe, response), 1)
        self.assertEqual(self.call(probe, self.reply(), exit_code=9), 1)

    def test_policy_distinguishes_nodata_from_timeout_and_mixed_answers(self):
        empty = self.reply(records=())
        blocked = "doubleclick.net. 60 IN A 0.0.0.0"
        for probe in ("dns_block_aaaa_ok", "dns_disabled_aaaa_ok"):
            self.assertEqual(self.call(probe, empty), 0)
            self.assertEqual(self.call(probe, "", 9), 1)
            self.assertEqual(self.call(probe, self.reply("SERVFAIL", records=())), 1)
        self.assertEqual(self.call("dns_block_a_ok", empty), 1)
        self.assertEqual(self.call("dns_block_a_ok", self.reply(records=(blocked,))), 0)
        mixed = self.reply(records=(blocked, "doubleclick.net. 60 IN A 203.0.113.5"))
        for probe in ("dns_block_a_ok", "dns_positive_a_ok"):
            self.assertEqual(self.call(probe, mixed), 1)

    def test_validator_needs_ad_and_a_successful_positive_response(self):
        probe = "unbound_dnssec_ad_ok"
        self.assertEqual(self.call(probe, self.reply(flags="qr ad rd ra")), 0)
        self.assertEqual(self.call(probe, self.reply(flags="qr rd ra")), 1)
        self.assertEqual(self.call(probe, self.reply("SERVFAIL", records=())), 1)
        self.assertEqual(self.call(probe, self.reply(records=())), 1)

    def test_bogus_probe_requires_a_complete_empty_servfail_reply(self):
        probe = "unbound_dnssec_sigfail_ok"
        failure = self.reply("SERVFAIL", flags="qr rd ra", records=())
        self.assertEqual(self.call(probe, failure), 0)
        self.assertEqual(self.call(probe, failure, exit_code=9), 1)
        self.assertEqual(self.call(probe, self.reply("SERVFAIL")), 1)
        self.assertEqual(self.call(probe, self.reply("SERVFAIL", flags="qr tc rd ra", records=())), 1)
        self.assertEqual(self.call(probe, self.reply("REFUSED", records=())), 1)
        self.assertEqual(self.call(probe, ";; communications error: timed out", exit_code=9), 1)
