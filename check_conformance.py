"""Executable compatibility cases for the supported HTTP and WebSocket subset."""
import http.client
import shutil
import socket
import subprocess

from check import expect, frame, headers, receive, server, upgrade

SERVERS = (("bazel-bin/ws_echo", None), ("bazel-bin/ws_ring", "epoll"),
           ("bazel-bin/ws_ring", 64))
HEALTH = b"GET /health HTTP/1.1\r\nHost: localhost\r\n"
WS = (b"GET /ws HTTP/1.1\r\nHost: localhost\r\nUpgrade: websocket\r\n"
      b"Connection: upgrade\r\nSec-WebSocket-Version: 13\r\n"
      b"Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n")


def connect(addr):
    return socket.create_connection(addr, timeout=5)


def http_cases(addr):
    client = http.client.HTTPConnection(*addr, timeout=5)
    try:
        client.connect()
        original = client.sock
        for _ in range(2):
            client.request("GET", "/health")
            response = client.getresponse()
            assert response.status == 200 and response.read() == b"ok"
            assert client.sock is original
    finally:
        client.close()

    for field in (b"Bad(Name): value", b"X/Y: value", b"X: a\x00b", b"X: a\rb",
                  b"X: a\nb", b"X: \x7f", b"X: \x0b", b"X: a\r\n continuation"):
        with connect(addr) as s:
            s.sendall(HEALTH + field + b"\r\n\r\n")
            assert headers(s).startswith(b"HTTP/1.1 400 "), field
            assert s.recv(1) == b""

    for request in (HEALTH.replace(b"\r\nHost", b"\nHost"),
                    WS + b"sEc-WeBsOcKeT-vErSiOn: 13\r\n",
                    WS.replace(b"Version: 13", b"Version: 8") + b"Sec-WebSocket-Version: 13\r\n"):
        with connect(addr) as s:
            s.sendall(request + b"\r\n")
            assert headers(s).startswith(b"HTTP/1.1 400 "), request
            assert s.recv(1) == b""

    # Legal punctuation and horizontal tabs, with the first header ending
    # exactly at the cap. A second pipelined request must survive.
    start = HEALTH + b"X!#$%&'*+-.^_`|~:\t"
    exact = start + b"a" * (8192 - len(start) - 4) + b"\r\n\r\n"
    with connect(addr) as s:
        s.sendall(exact + HEALTH + b"\r\n")
        for _ in range(2):
            assert headers(s).startswith(b"HTTP/1.1 200 ")
            assert receive(s, 2) == b"ok"
    with connect(addr) as s:
        s.sendall(exact[:-4] + b"a\r\n\r")
        assert headers(s).startswith(b"HTTP/1.1 400 ")

    with connect(addr) as s:
        request = WS.replace(b": websocket", b": example,\tWebSocket")
        s.sendall(request + b"\r\n" + frame(137, b"ready"))
        response = headers(s)
        assert response.startswith(b"HTTP/1.1 101 ")
        assert b"Sec-WebSocket-Accept: s3pPLMBiTxaQ9kYGzzhZRbK+xOo=\r\n" in response
        expect(s, 138, b"ready")


def websocket_cases(addr):
    # Sweep FIN, all reserved bits and every opcode with an empty payload.
    for first in range(256):
        with connect(addr) as s:
            upgrade(s, frame(first, b"") + frame(137, b"next"))
            if first == 136:
                expect(s, 136, b"")
            elif first in (129, 130, 137, 138):
                if first != 138:
                    expect(s, 138 if first == 137 else first, b"")
                expect(s, 138, b"next")
                continue
            else:
                expect(s, 136, (1002).to_bytes(2, "big"))
            assert s.recv(1) == b""

    # RFC 6455 section 5.7 and a mixed run across all SIMD tail widths.
    with connect(addr) as s:
        upgrade(s, bytes.fromhex("81 85 37 fa 21 3d 7f 9f 4d 51 58"))
        expect(s, 129, b"Hello")
        payloads = [bytes(range(n)) for n in range(128)]
        s.sendall(b"".join(frame(130, p) for p in payloads))
        for payload in payloads:
            expect(s, 130, payload)


if __name__ == "__main__":
    node = shutil.which("node")
    if node and subprocess.check_output(
            [node, "-p", "typeof WebSocket"], text=True, timeout=5).strip() != "function":
        node = None
    if not node:
        print("Skipping independent WebSocket client (need Node.js with built-in WebSocket)")
    for binary, mode in SERVERS:
        with server(binary, workers=mode) as (addr, _):
            http_cases(addr)
            websocket_cases(addr)
            if node:
                subprocess.run([node, "tests/interop.mjs", str(addr[1])], check=True, timeout=10)
            print(binary, mode or "native", "compatibility cases passed", flush=True)
