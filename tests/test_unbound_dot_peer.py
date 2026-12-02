from concurrent.futures import ThreadPoolExecutor
import runpy
import socket
import ssl
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DOT = runpy.run_path(str(ROOT / "scripts/lib/dns-dot-proxy.py"))


class UnboundDoTPeerTests(unittest.TestCase):
    def test_diagnostic_reads_only_named_root_forwarders(self):
        config = (ROOT / "config/unbound/unbound.conf").read_text(encoding="utf-8")
        peers = DOT["unbound_dot_peers"](config)
        self.assertEqual(peers, [("1.1.1.2", 853, "security.cloudflare-dns.com"),
                                 ("1.0.0.2", 853, "security.cloudflare-dns.com")])
        for invalid in (
            config.replace("forward-tls-upstream: yes", "forward-tls-upstream: no"),
            config.replace("1.1.1.2@853#security.cloudflare-dns.com", "1.1.1.2@853"),
            config.replace("1.1.1.2@853", "127.0.0.1@853"),
            config + '\nforward-zone:\n  name: "."\n',
        ):
            with self.subTest(invalid=invalid.splitlines()[-2:]), self.assertRaises(ValueError):
                DOT["unbound_dot_peers"](invalid)

    def test_loopback_requires_trust_hostname_and_positive_matching_dns(self):
        hostname = "resolver.example.test"
        with tempfile.TemporaryDirectory(prefix="unbound-dot-test-") as directory:
            cert, key = (Path(directory) / name for name in ("cert.pem", "key.pem"))
            subprocess.run([
                "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                "-subj", f"/CN={hostname}", "-addext", f"subjectAltName=DNS:{hostname}",
                "-keyout", str(key), "-out", str(cert),
            ], check=True, capture_output=True, timeout=10)
            server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            server_context.load_cert_chain(cert, key)
            trusted = ssl.create_default_context(cafile=str(cert))

            def run(name, context, *, flags=0x8180, answer=True, wrong_id=False):
                with socket.socket() as listener:
                    listener.settimeout(3)
                    listener.bind(("127.0.0.1", 0))
                    listener.listen(1)
                    port = listener.getsockname()[1]

                    def serve():
                        with listener.accept()[0] as raw:
                            raw.settimeout(3)
                            try:
                                with server_context.wrap_socket(raw, server_side=True) as conn:
                                    read = DOT["_recv_exact"]
                                    size = struct.unpack("!H", read(conn, 2))[0]
                                    query = read(conn, size)
                                    txn = bytes([query[0] ^ 1]) + query[1:2] if wrong_id else query[:2]
                                    reply = txn + struct.pack("!5H", flags, 1, int(answer), 0, 0) + query[12:]
                                    if answer:
                                        reply += bytes.fromhex("c00c000100010000003c0004681084e5")
                                    conn.sendall(struct.pack("!H", len(reply)) + reply)
                            except ssl.SSLError:
                                return  # The certificate-negative cases abort the handshake.

                    with ThreadPoolExecutor(max_workers=1) as worker:
                        task = worker.submit(serve)
                        try:
                            DOT["probe_dot_peer"](("127.0.0.1", port, name), context)
                        finally:
                            task.result(timeout=4)

            run(hostname, trusted)
            with self.assertRaises(ssl.SSLCertVerificationError):
                run(hostname, ssl.create_default_context())
            with self.assertRaises(ssl.SSLCertVerificationError):
                run("other.example.test", trusted)
            with self.assertRaisesRegex(ValueError, "NOERROR"):
                run(hostname, trusted, flags=0x8182, answer=False)
            with self.assertRaisesRegex(ValueError, "no global A"):
                run(hostname, trusted, answer=False)
            with self.assertRaisesRegex(ValueError, "unmatched"):
                run(hostname, trusted, wrong_id=True)
