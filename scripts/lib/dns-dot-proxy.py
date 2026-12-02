#!/usr/bin/env python3
"""Host :53 → DNS-over-TLS. Docker/AGH olunca systemd unit durur."""
from __future__ import annotations

import errno
import ipaddress
import os
import re
import selectors
import socket
import ssl
import struct
import sys
import threading
import time
from collections import OrderedDict
from functools import lru_cache
from pathlib import Path

UPSTREAMS = (
    ("1.1.1.2", 853, "security.cloudflare-dns.com"),
    ("1.0.0.2", 853, "security.cloudflare-dns.com"),
    ("9.9.9.9", 853, "dns.quad9.net"),
    ("94.140.14.14", 853, "dns.adguard-dns.com"),
)
_SSL_CTX = ssl.create_default_context()
DOT_TIMEOUT = 3.0
# Reused TLS sessions: a fresh handshake per query costs ~2 RTT on a slow fallback path.
POOL_MAX_IDLE = 4
POOL_IDLE_SEC = 20.0
# Answers are cached for their (decremented) TTL, capped so a fallback episode stays fresh.
CACHE_MAX = int(os.environ.get("DNS_FALLBACK_CACHE_MAX", "4096"))
CACHE_TTL_CAP = 300
LISTEN_PORT = int(os.environ.get("DNS_FALLBACK_PORT", "53"))
# ponytail: EADDRINUSE retry. Tavan sonsuz bekleme; unit stop = AGH geri.
BIND_RETRY_SEC = float(os.environ.get("DNS_FALLBACK_BIND_RETRY_SEC", "0.5"))
BIND_WAIT_SEC = float(os.environ.get("DNS_FALLBACK_BIND_WAIT_SEC", "0"))
MAX_DNS = 4096
QTYPE_AAAA = 28
DISABLE_AAAA = os.environ.get("DNS_FALLBACK_DISABLE_AAAA", "true").strip().lower() in (
    "1",
    "true",
    "yes",
)
# ponytail: thread-per-query. Ceiling LAN storm; upgrade ThreadPoolExecutor.
MAX_INFLIGHT = int(os.environ.get("DNS_FALLBACK_MAX_INFLIGHT", "64"))
_INFLIGHT = threading.Semaphore(MAX_INFLIGHT)
ALLOWED = (
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
)
DNS6_PREFIXES = Path("/run/pi-gateway-dns6-prefixes")


@lru_cache(maxsize=1)
def _lan_dns6_prefixes(_tick: int) -> tuple[ipaddress.IPv6Network, ...]:
    try:
        lines = DNS6_PREFIXES.read_text(encoding="ascii").splitlines()
    except (OSError, UnicodeError):
        return ()
    result = []
    for line in lines:
        try:
            net = ipaddress.IPv6Network(line.strip())
        except ValueError:
            continue
        if net.prefixlen >= 64 and net.subnet_of(ipaddress.IPv6Network("2000::/3")):
            result.append(net)
    return tuple(result)


def allowed(addr: str) -> bool:
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        return False
    return any(ip in net for net in ALLOWED) or (
        isinstance(ip, ipaddress.IPv6Address) and ip.is_global
        and any(ip in net for net in _lan_dns6_prefixes(int(time.monotonic())))
    )


def _skip_qname(q: bytes, i: int) -> int:
    n = len(q)
    while i < n:
        lab = q[i]
        if lab == 0:
            return i + 1
        if lab & 0xC0 == 0xC0:
            return i + 2
        i += 1 + lab
    return n


def qtype(q: bytes) -> int:
    if len(q) < 16:
        return 0
    i = _skip_qname(q, 12)
    if i + 2 > len(q):
        return 0
    return int.from_bytes(q[i : i + 2], "big")


def servfail(q: bytes) -> bytes:
    """RCODE=2. Kuyruk doluysa sessiz drop yerine istemci tekrar denesin."""
    if len(q) < 12:
        return b""
    qdcount = int.from_bytes(q[4:6], "big")
    if qdcount < 1:
        return q[:2] + b"\x81\x82\x00\x00\x00\x00\x00\x00\x00\x00"
    end = _skip_qname(q, 12) + 4
    if end > len(q) or end < 12:
        return b""
    return q[:2] + b"\x81\x82\x00\x01\x00\x00\x00\x00\x00\x00" + q[12:end]


def nodata(q: bytes) -> bytes:
    """NOERROR + empty answer (NODATA). Happy Eyeballs AAAA bekletmesin."""
    if len(q) < 16:
        return b""
    qdcount = int.from_bytes(q[4:6], "big")
    if qdcount < 1:
        return b""
    end = _skip_qname(q, 12) + 4
    if end > len(q) or end < 16:
        return b""
    return q[:2] + b"\x81\x80\x00\x01\x00\x00\x00\x00\x00\x00" + q[12:end]


def _answer(q: bytes) -> bytes:
    if DISABLE_AAAA and qtype(q) == QTYPE_AAAA:
        return nodata(q)
    return resolve(q)


_POOL: dict[tuple[str, int], list[tuple[float, ssl.SSLSocket]]] = {}
_POOL_LOCK = threading.Lock()


def _pool_get(key: tuple[str, int]) -> ssl.SSLSocket | None:
    now = time.monotonic()
    with _POOL_LOCK:
        idle = _POOL.get(key, [])
        while idle:
            since, conn = idle.pop()
            if now - since < POOL_IDLE_SEC:
                return conn
            conn.close()
    return None


def _pool_put(key: tuple[str, int], conn: ssl.SSLSocket) -> None:
    with _POOL_LOCK:
        idle = _POOL.setdefault(key, [])
        if len(idle) < POOL_MAX_IDLE:
            idle.append((time.monotonic(), conn))
            return
    conn.close()


def _recv_exact(conn: ssl.SSLSocket, size: int) -> bytes:
    buf = b""
    while len(buf) < size:
        chunk = conn.recv(size - len(buf))
        if not chunk:
            raise OSError("dot eof")
        buf += chunk
    return buf


def _exchange(conn: ssl.SSLSocket, payload: bytes) -> bytes:
    conn.settimeout(DOT_TIMEOUT)
    conn.sendall(payload)
    (n,) = struct.unpack("!H", _recv_exact(conn, 2))
    if n == 0 or n > MAX_DNS:
        raise OSError("dot len")
    return _recv_exact(conn, n)


def query_dot(q: bytes) -> bytes:
    if not q or len(q) > MAX_DNS:
        return b""
    payload = struct.pack("!H", len(q)) + q
    last_err: OSError | None = None
    for host, port, sni in UPSTREAMS:
        key = (host, port)
        pooled = _pool_get(key)
        if pooled is not None:
            try:
                body = _exchange(pooled, payload)
                _pool_put(key, pooled)
                return body
            except OSError:
                pooled.close()  # server closed the idle session; retry with a fresh one
        raw: socket.socket | None = None
        try:
            raw = socket.create_connection((host, port), timeout=DOT_TIMEOUT)
            tls = _SSL_CTX.wrap_socket(raw, server_hostname=sni)
            raw = None
            try:
                body = _exchange(tls, payload)
            except OSError:
                tls.close()
                raise
            _pool_put(key, tls)
            return body
        except OSError as exc:
            if raw is not None:
                try:
                    raw.close()
                except OSError:
                    pass
            last_err = exc
    if last_err is not None:
        raise last_err
    return b""


def _skip_name(m: bytes, i: int) -> int:
    while i < len(m):
        lab = m[i]
        if lab == 0:
            return i + 1
        if lab & 0xC0 == 0xC0:
            return i + 2
        i += 1 + lab
    raise ValueError("truncated name")


def unbound_dot_peers(config: str) -> list[tuple[str, int, str]]:
    # Read only the repository's explicit root forward-zone, not includes or inherited defaults.
    zones = []
    section = None
    for raw in config.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if not raw[0].isspace():
            section = [] if line == "forward-zone:" else None
            if section is not None:
                zones.append(section)
        elif section is not None:
            section.append(re.split(r"\s+#", line, maxsplit=1)[0].rstrip())
    roots = [zone for zone in zones if any(re.fullmatch(r'name:\s*(?:"\."|\.)', line) for line in zone)]
    if len(roots) != 1:
        raise ValueError("expected one explicit root forward-zone")
    zone = roots[0]
    tls_flags = [line for line in zone if line.startswith("forward-tls-upstream:")]
    if len(tls_flags) != 1 or not re.fullmatch(r"forward-tls-upstream:\s*yes", tls_flags[0]):
        raise ValueError("root forward-zone does not require TLS")
    if any(line.startswith("forward-host:") for line in zone):
        raise ValueError("expected explicit forward addresses")
    peers = []
    for line in zone:
        if not line.startswith("forward-addr:"):
            continue
        match = re.fullmatch(r"forward-addr:\s*([0-9.]+)@853#([a-zA-Z0-9.-]+)", line)
        if not match:
            raise ValueError("expected IPv4@853#tls-name")
        host = ipaddress.IPv4Address(match[1])
        name = match[2]
        if not host.is_global or host.is_multicast or "." not in name or len(name) > 253 or not all(
            re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", label)
            for label in name.split(".")
        ):
            raise ValueError("invalid named DoT peer")
        peers.append((str(host), 853, name))
    if not 1 <= len(peers) <= 2 or len({peer[0] for peer in peers}) != len(peers):
        raise ValueError("expected one or two distinct peers")
    return peers


def probe_dot_peer(peer: tuple[str, int, str], context: ssl.SSLContext = _SSL_CTX) -> None:
    host, port, name = peer
    query = os.urandom(2) + bytes.fromhex("01000001000000000000") + b"\x0acloudflare\x03com\x00\x00\x01\x00\x01"
    with socket.create_connection((host, port), timeout=DOT_TIMEOUT) as raw:
        with context.wrap_socket(raw, server_hostname=name) as tls:
            reply = _exchange(tls, struct.pack("!H", len(query)) + query)
    if len(reply) < len(query) or reply[:2] != query[:2] or reply[12:len(query)] != query[12:]:
        raise ValueError("unmatched DNS response")
    flags, questions, answers = struct.unpack("!HHH", reply[2:8])
    if flags & 0xFA0F != 0x8000 or questions != 1:
        raise ValueError("not a complete NOERROR DNS response")
    ttl_fields(reply)  # Reject truncated records before inspecting the answer section.
    offset = len(query)
    for _ in range(answers):
        offset = _skip_name(reply, offset)
        kind, cls, _, length = struct.unpack("!HHIH", reply[offset:offset + 10])
        offset += 10
        if (kind, cls, length) == (1, 1, 4):
            address = ipaddress.IPv4Address(reply[offset:offset + 4])
            if address.is_global and not address.is_multicast:
                return
        offset += length
    raise ValueError("no global A record in DNS answer")


def check_unbound_dot(path: Path) -> int:
    try:
        with path.open(encoding="utf-8") as source:
            config = source.read(65_537)
        if len(config) > 65_536:
            raise ValueError("Unbound configuration exceeds 64 KiB")
        peers = unbound_dot_peers(config)
    except (OSError, ValueError) as exc:
        print(f"[WARN] Unbound DoT configuration not checked: {exc}", flush=True)
        return 1
    failures = 0
    for peer in peers:
        host, port, name = peer
        try:
            probe_dot_peer(peer)
            print(f"[OK] DoT {host}:{port} ({name}): trusted TLS, DNS A response", flush=True)
        except (OSError, ValueError) as exc:
            failures += 1
            print(f"[WARN] DoT {host}:{port} ({name}): {exc}", flush=True)
    return int(failures > 0)


def ttl_fields(resp: bytes) -> list[tuple[int, int]]:
    """(offset, ttl) of every TTL in the answer/authority/additional sections (OPT excluded)."""
    if len(resp) < 12:
        raise ValueError("short")
    qd, an, ns, ar = struct.unpack("!4H", resp[4:12])
    i = 12
    for _ in range(qd):
        i = _skip_name(resp, i) + 4
    out = []
    for _ in range(an + ns + ar):
        i = _skip_name(resp, i)
        if i + 10 > len(resp):
            raise ValueError("truncated rr")
        rtype, _cls, ttl, rdlen = struct.unpack("!HHIH", resp[i:i + 10])
        if rtype != 41:
            out.append((i + 4, ttl))
        i += 10 + rdlen
    if i > len(resp):
        raise ValueError("truncated rdata")
    return out


class AnswerCache:
    def __init__(self, limit: int = CACHE_MAX) -> None:
        self.limit = limit
        self._data: OrderedDict[bytes, tuple[float, float, bytes, list[tuple[int, int]]]] = OrderedDict()
        self._lock = threading.Lock()

    @staticmethod
    def key(q: bytes) -> bytes | None:
        # OPT and other request metadata belong to a single transaction.
        if len(q) < 17 or q[4:12] != b"\x00\x01\x00\x00\x00\x00\x00\x00":
            return None
        try:
            end = _skip_name(q, 12) + 4
        except ValueError:
            return None
        return q[2:end] if end == len(q) else None

    def get(self, q: bytes, now: float | None = None) -> bytes | None:
        k = self.key(q)
        if k is None:
            return None
        now = time.monotonic() if now is None else now
        with self._lock:
            hit = self._data.get(k)
            if hit is None:
                return None
            stored, expires, resp, ttls = hit
            if now >= expires:
                del self._data[k]
                return None
            self._data.move_to_end(k)
        out = bytearray(q[:2] + resp[2:])
        age = int(now - stored)
        for off, ttl in ttls:
            out[off:off + 4] = struct.pack("!I", max(0, ttl - age))
        return bytes(out)

    def put(self, q: bytes, resp: bytes, now: float | None = None) -> None:
        k = self.key(q)
        if k is None or len(resp) < 12 or resp[2] & 0x02 or resp[10:12] != b"\x00\x00":
            return
        if resp[3] & 0x0F not in (0, 3):  # only NOERROR / NXDOMAIN
            return
        try:
            ttls = ttl_fields(resp)
        except ValueError:
            return
        ttl = min([t for _, t in ttls] or [0])
        if ttl <= 0:
            return
        now = time.monotonic() if now is None else now
        with self._lock:
            self._data[k] = (now, now + min(ttl, CACHE_TTL_CAP), resp, ttls)
            self._data.move_to_end(k)
            while len(self._data) > self.limit:
                self._data.popitem(last=False)


_CACHE = AnswerCache()


def resolve(q: bytes) -> bytes:
    hit = _CACHE.get(q)
    if hit is not None:
        return hit
    resp = query_dot(q)
    if resp:
        _CACHE.put(q, resp)
    return resp


def _client_allowed(host: str) -> bool:
    if host.startswith("::ffff:"):
        host = host[7:]
    return allowed(host)


def _handle_udp(sock: socket.socket, data: bytes, src: tuple) -> None:
    if not _client_allowed(src[0]):
        return
    try:
        ans = _answer(data)
    except OSError:
        ans = servfail(data)
    if ans:
        try:
            sock.sendto(ans, src)
        except OSError:
            pass


def _tcp_busy(conn: socket.socket) -> None:
    """Kuyruk dolu: main select loop'u bloklamadan baglantiyi hemen kapat."""
    try:
        conn.close()
    except OSError:
        pass


def _recv_exact_deadline(conn: socket.socket, size: int, deadline: float) -> bytes:
    buf = b""
    while len(buf) < size:
        rem = deadline - time.monotonic()
        if rem <= 0:
            raise TimeoutError("tcp deadline")
        conn.settimeout(min(DOT_TIMEOUT, rem))
        chunk = conn.recv(size - len(buf))
        if not chunk:
            raise OSError("tcp eof")
        buf += chunk
    return buf


def _handle_tcp(conn: socket.socket, addr: tuple) -> None:
    host = addr[0]
    if host.startswith("::ffff:"):
        host = host[7:]
    try:
        if not allowed(host):
            return
        deadline = time.monotonic() + 4.0
        hdr = _recv_exact_deadline(conn, 2, deadline)
        (n,) = struct.unpack("!H", hdr)
        if n == 0 or n > MAX_DNS:
            return
        q = _recv_exact_deadline(conn, n, deadline)
        ans = _answer(q)
        if ans and time.monotonic() < deadline:
            conn.settimeout(max(0.2, deadline - time.monotonic()))
            conn.sendall(struct.pack("!H", len(ans)) + ans)
    except (OSError, TimeoutError):
        return
    finally:
        conn.close()


def _bind(family: int, kind: int) -> tuple[socket.socket | None, int | None]:
    sock = socket.socket(family, kind)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if family == socket.AF_INET6:
        sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
    try:
        if family == socket.AF_INET6:
            sock.bind(("::", LISTEN_PORT))
        else:
            sock.bind(("0.0.0.0", LISTEN_PORT))
    except OSError as exc:
        sock.close()
        err = exc.errno
        if err not in (
            errno.EADDRINUSE,
            errno.EAFNOSUPPORT,
            errno.EADDRNOTAVAIL,
        ):
            print(f"[dns-dot-proxy] bind fail {family}/{kind}: {exc}", file=sys.stderr)
        return None, err
    if kind == socket.SOCK_STREAM:
        sock.listen(32)
    sock.setblocking(False)
    return sock, None


def bind_ready(results: list[tuple[bool, int | None, bool]]) -> bool:
    """(bound, errno, required). Kismi bind yasak: bir soket mesgulse hepsini birak."""
    got = need = 0
    conflict = False
    for bound, err, required in results:
        if required:
            need += 1
        if bound:
            if required:
                got += 1
            continue
        if err in (errno.EAFNOSUPPORT, errno.EADDRNOTAVAIL) and not required:
            continue
        conflict = True
    return (not conflict) and need > 0 and got == need


def _spawn(target, args) -> bool:
    if not _INFLIGHT.acquire(blocking=False):
        return False
    def _run() -> None:
        try:
            target(*args)
        finally:
            _INFLIGHT.release()
    threading.Thread(target=_run, daemon=True).start()
    return True


def _drop_bind(sel: selectors.BaseSelector, held: list[socket.socket]) -> None:
    for sock in held:
        try:
            sel.unregister(sock)
        except KeyError:
            pass
        sock.close()
    sel.close()


def serve() -> int:
    deadline = None if BIND_WAIT_SEC <= 0 else time.monotonic() + BIND_WAIT_SEC
    logged_wait = False
    slots = (
        (socket.AF_INET, socket.SOCK_DGRAM, True),
        (socket.AF_INET, socket.SOCK_STREAM, True),
        (socket.AF_INET6, socket.SOCK_DGRAM, False),
        (socket.AF_INET6, socket.SOCK_STREAM, False),
    )
    sel: selectors.BaseSelector | None = None
    while True:
        sel = selectors.DefaultSelector()
        held: list[socket.socket] = []
        results: list[tuple[bool, int | None, bool]] = []
        for family, kind, required in slots:
            sock, err = _bind(family, kind)
            if sock is not None:
                sel.register(sock, selectors.EVENT_READ, kind)
                held.append(sock)
                results.append((True, None, required))
            else:
                results.append((False, err, required))
        if bind_ready(results):
            break
        _drop_bind(sel, held)
        sel = None
        if deadline is not None and time.monotonic() >= deadline:
            print("[dns-dot-proxy] HATA: :53 bind yok (AGH elinde?)", file=sys.stderr)
            return 75
        if not logged_wait:
            print("[dns-dot-proxy] :53 mesgul — tam bind bekle (kismi yok)", flush=True)
            logged_wait = True
        time.sleep(max(BIND_RETRY_SEC, 0.05))
    assert sel is not None
    print(f"[dns-dot-proxy] listen :{LISTEN_PORT} sockets={len(held)}", flush=True)
    while True:
        for key, _ in sel.select():
            sock = key.fileobj
            kind = key.data
            if kind == socket.SOCK_DGRAM:
                try:
                    data, src = sock.recvfrom(MAX_DNS)
                except OSError:
                    continue
                if not _client_allowed(src[0]):
                    continue
                if not _spawn(_handle_udp, (sock, data, src)):
                    fail = servfail(data)
                    if fail:
                        try:
                            sock.sendto(fail, src)
                        except OSError:
                            pass
            else:
                try:
                    conn, addr = sock.accept()
                except OSError:
                    continue
                if not _spawn(_handle_tcp, (conn, addr)):
                    _tcp_busy(conn)


def self_check() -> None:
    assert allowed("127.0.0.1")
    assert allowed("192.168.1.50")
    assert allowed("100.64.1.1")
    assert allowed("::1")
    assert not allowed("8.8.8.8")
    assert not allowed("1.1.1.1")
    packed = struct.pack("!H", 12) + b"abcdefghijkl"
    assert struct.unpack("!H", packed[:2])[0] == 12
    aaaa_q = bytes.fromhex("000101000001000000000000016100001c0001")
    assert qtype(aaaa_q) == QTYPE_AAAA
    aaaa_r = nodata(aaaa_q)
    assert aaaa_r[:2] == aaaa_q[:2]
    assert aaaa_r[2] & 0x80
    assert aaaa_r[6:8] == b"\x00\x00"
    busy = servfail(aaaa_q)
    assert busy[2:4] == b"\x81\x82"
    assert busy[6:8] == b"\x00\x00"
    a_q = bytes.fromhex("00010100000100000000000001610000010001")
    assert qtype(a_q) == 1
    assert MAX_INFLIGHT >= 1
    assert BIND_RETRY_SEC > 0
    assert BIND_WAIT_SEC >= 0
    assert bind_ready(
        [(True, None, True), (True, None, True), (True, None, False), (True, None, False)]
    )
    assert bind_ready(
        [
            (True, None, True),
            (True, None, True),
            (False, errno.EAFNOSUPPORT, False),
            (False, errno.EAFNOSUPPORT, False),
        ]
    )
    # UDP bos, TCP AGH'de: yarim bind servis etme (canli 2026-10-21).
    assert not bind_ready(
        [
            (True, None, True),
            (False, errno.EADDRINUSE, True),
            (True, None, False),
            (False, errno.EADDRINUSE, False),
        ]
    )
    assert not bind_ready(
        [(False, errno.EADDRINUSE, True), (False, errno.EADDRINUSE, True)]
    )
    assert _INFLIGHT.acquire(blocking=False)
    _INFLIGHT.release()
    assert callable(_handle_tcp)
    assert callable(_tcp_busy)
    # cache: A example.com, TTL 120 -> served with the client's ID and a decremented TTL
    query = bytes.fromhex("abcd01000001000000000000076578616d706c6503636f6d0000010001")
    answer = bytes.fromhex("abcd81800001000100000000076578616d706c6503636f6d0000010001"
                           "c00c00010001000000780004c0000201")
    cache = AnswerCache(limit=2)
    cache.put(query, answer, now=100.0)
    hit = cache.get(b"\x12\x34" + query[2:], now=130.0)
    assert hit is not None and hit[:2] == b"\x12\x34"
    assert ttl_fields(hit) == [(ttl_fields(answer)[0][0], 90)]
    assert cache.get(query, now=221.0) is None
    print("[dns-dot-proxy] self-check OK")


if __name__ == "__main__":
    if sys.argv[1:] == ["--self-check"]:
        self_check()
        sys.exit(0)
    if len(sys.argv) == 3 and sys.argv[1] == "--probe-unbound":
        sys.exit(check_unbound_dot(Path(sys.argv[2])))
    if len(sys.argv) != 1:
        sys.exit("Usage: dns-dot-proxy.py [--self-check | --probe-unbound CONFIG]")
    sys.exit(serve())
