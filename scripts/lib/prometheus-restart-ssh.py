"""Relay one restart V1 frame between dedicated SSH and a privileged local broker."""

import json
import os
import signal
import socket
import struct
import sys
import time


ACCOUNT = "prometheus-restart"
SOCKET_PATH = "/run/prometheus-restart/broker.sock"
MAX_FRAME = 1024
INPUT_SECONDS = 5
REPLY_SECONDS = 24
PEER_CREDENTIALS = struct.Struct("=iII")


def valid_frame(data: bytes) -> bool:
    return len(data) <= MAX_FRAME and data.endswith(b"\n") and b"\n" not in data[:-1]


def receive_frame(connection: socket.socket, seconds: float) -> bytes:
    deadline = time.monotonic() + seconds
    data = bytearray()
    while len(data) <= MAX_FRAME:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("restart frame timed out")
        connection.settimeout(remaining)
        chunk = connection.recv(MAX_FRAME + 1 - len(data))
        if not chunk:
            break
        data.extend(chunk)
    return bytes(data)


def peer_uid(connection: socket.socket) -> int:
    if sys.platform != "linux":
        raise OSError("Linux socket credentials required")
    _, uid, _ = PEER_CREDENTIALS.unpack(
        connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, PEER_CREDENTIALS.size)
    )
    return uid


def encode_reply(reply: dict) -> bytes:
    return json.dumps(reply, separators=(",", ":"), allow_nan=False).encode("ascii") + b"\n"


def error_frame(code: str) -> bytes:
    return encode_reply({"version": 1, "error": code})


def relay(request: bytes, path: str = SOCKET_PATH) -> bytes:
    if not valid_frame(request):
        return error_frame("invalid_request")
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(1)
            connection.connect(path)
            if peer_uid(connection) != 0:
                return error_frame("unavailable")
            connection.sendall(request)
            connection.shutdown(socket.SHUT_WR)
            reply = receive_frame(connection, REPLY_SECONDS)
            return reply if valid_frame(reply) else error_frame("unavailable")
    except OSError:
        return error_frame("unavailable")


def serve_connection(connection: socket.socket, authorized_uid: int, respond) -> None:
    """Handle one accepted socket. The broker, never the SSH client, supplies the UID."""
    try:
        if authorized_uid <= 0 or peer_uid(connection) != authorized_uid:
            return
        request = receive_frame(connection, INPUT_SECONDS)
        reply = encode_reply(respond(ACCOUNT, request)) if valid_frame(request) else error_frame("invalid_request")
        if not valid_frame(reply):
            reply = error_frame("unavailable")
        connection.settimeout(1)
        connection.sendall(reply)
    except OSError:
        # A disconnected client does not authorize a retry.
        return


def main() -> int:
    if sys.argv[1:] or os.environ.get("SSH_ORIGINAL_COMMAND") != ACCOUNT:
        return 2
    # Read to EOF before connecting, so a second line cannot hide behind a valid first frame.
    signal.alarm(INPUT_SECONDS)
    try:
        request = sys.stdin.buffer.read(MAX_FRAME + 1)
    finally:
        signal.alarm(0)
    sys.stdout.buffer.write(relay(request))
    return 0


if __name__ == "__main__":
    sys.exit(main())
