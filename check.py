"""Loopback protocol tests for either build, using only Python's standard library."""
import base64
import hashlib
import os
import socket
import struct
import subprocess
import sys
import time
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from select import select


@contextmanager
def server(binary, cpu=None, workers=None, mode=None, extra_args=()):
    cmd = [binary] if cpu is None else ["taskset", "-c", str(cpu), binary]
    if workers is not None:
        cmd.append(str(workers))
    if mode is not None:
        assert workers is not None
        cmd.append(mode)
    cmd.extend(extra_args)
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE)
    try:
        assert select([proc.stdout], [], [], 5)[0], "server startup timed out"
        port = int(proc.stdout.readline())
        yield ("127.0.0.1", port), proc
        assert proc.poll() is None, proc.returncode
    finally:
        proc.terminate()
        proc.wait(timeout=5)
        proc.stdout.close()


def receive(s, n):
    data = bytearray()
    while len(data) < n:
        chunk = s.recv(n - len(data))
        assert chunk, (n, data[:100])
        data.extend(chunk)
    return bytes(data)


def headers(s):
    data = bytearray()
    while not data.endswith(b"\r\n\r\n"):
        data.extend(receive(s, 1))
        assert len(data) < 4096
    return bytes(data)


def upgrade(s, extra=b"", split=False, path=b"/ws"):
    key = base64.b64encode(os.urandom(16))
    request = (b"GET " + path + b" HTTP/1.1\r\nHost: localhost\r\nUpgrade: WebSocket\r\n"
               b"Connection: keep-alive, Upgrade\r\nSec-WebSocket-Version: 13\r\n"
               b"sec-websocket-key: " + key + b"\r\n\r\n")
    if split:
        s.sendall(request[:-1])
        time.sleep(.01)
        request = request[-1:]
    s.sendall(request + extra)
    response = headers(s)
    token = base64.b64encode(hashlib.sha1(key + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest())
    assert response.startswith(b"HTTP/1.1 101 "), response
    assert b"Sec-WebSocket-Accept: " + token + b"\r\n" in response, response


def frame(op, data, masked=True):
    size = len(data)
    header = bytes([op, (127 if size >= 65536 else min(size, 126)) | (128 if masked else 0)])
    if size >= 65536:
        header += struct.pack(">Q", size)
    elif size >= 126:
        header += struct.pack(">H", size)
    if not masked:
        return header + data
    mask = os.urandom(4)
    return header + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data))


def expect(s, op, data):
    wire = frame(op, data, False)
    assert receive(s, len(wire)) == wire


def check(addr):
    def connect():
        return socket.create_connection(addr, timeout=3)

    health = b"GET /health HTTP/1.1\r\nHost: localhost\r\n"
    with connect() as s:
        s.sendall(health + b"\r\n" + health + b"Connection: close\r\n\r\n")
        for _ in range(2):
            assert headers(s).startswith(b"HTTP/1.1 200 ")
            assert receive(s, 2) == b"ok"
        assert s.recv(1) == b""
    # Densely pipelined health replies exceed the input buffer size.
    with connect() as s:
        request = b"GET /health HTTP/1.1\r\nHost:x\r\n\r\n"
        response = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok"
        s.sendall(request * 512)
        assert receive(s, len(response) * 512) == response * 512
    ws = (b"GET /ws HTTP/1.1\r\nHost: localhost\r\nUpgrade: websocket\r\n"
          b"Connection: Upgrade\r\nSec-WebSocket-Version: 13\r\n")
    key = b"Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n"
    for invalid in [
        b"GET /health HTTP/1.1\r\n\r\n", health + b"Content-Length: 5\r\n\r\n",
        health + b"Transfer-Encoding: chunked\r\n\r\n", health + b"bad header\r\n\r\n",
        b"GET /ws HTTP/1.1\r\nHost: localhost\r\n\r\n", b"x" * 8192,
        health + b"Host: duplicate\r\n\r\n", health + b"Content-Length : 5\r\n\r\n",
        ws + b"Connection: close\r\nConnection: Upgrade\r\n" + key + b"\r\n",
        ws + b"\r\n", ws + key * 2 + b"\r\n", ws + key.replace(b"Q==", b"R==") + b"\r\n",
        ws.replace(b"13", b"12") + key + b"\r\n",
        ws.replace(b": Upgrade", b": close, Upgrade") + key + b"\r\n",
    ]:
        with connect() as s:
            s.sendall(invalid)
            assert headers(s).startswith(b"HTTP/1.1 400 ")
            assert s.recv(1) == b""
    with connect() as s:
        upgrade(s, frame(129, b"hi") + frame(137, b"ping"), split=True)
        expect(s, 129, b"hi")
        expect(s, 138, b"ping")
        s.sendall(frame(138, b"ignore"))
        for n in [0, 1, 31, 32, 33, 63, 64, 65, 125, 126, 127, 128, 129, 1024, 4095, 4096]:
            data = os.urandom(n)
            wire = frame(130, data)
            s.sendall(wire[:3])
            time.sleep(.005)
            s.sendall(wire[3:])
            expect(s, 130, data)
        # A skipped Pong followed by one binary frame makes the in-place
        # reply start at a nonzero offset in the consumed batch.
        s.sendall(frame(138, b"x") + frame(130, b"after pong"))
        expect(s, 130, b"after pong")
        # A mixed batch crosses the 8192 byte read boundary. Earlier
        # replies must not be lost when the last binary frame is complete.
        mixed = [(130, os.urandom(n)) for n in [3000, 64, 4096, 125, 1024, 256]]
        s.sendall(b"".join(frame(op, data) for op, data in mixed))
        for op, data in mixed:
            expect(s, op, data)
        s.sendall(frame(136, b"\x03\xe8"))
        expect(s, 136, b"\x03\xe8")
        assert s.recv(1) == b""
    for wire, code in [(frame(130, b"x", False), 1002), (frame(129, b"\xff"), 1007),
                       (frame(137, b"x" * 126), 1002), (frame(131, b""), 1002),
                       (frame(136, b"\x03\xe8\xff"), 1007), (b"\x82\xff" + struct.pack(">Q", 65537), 1009),
                       (frame(136, struct.pack(">H", 1005)), 1002),
                       (frame(136, struct.pack(">H", 5000)), 1002),
                       (frame(128, b"x"), 1002), (b"\x82\xfe\x00\x01", 1002),
                       (b"\x82\xff" + struct.pack(">Q", 65535), 1002), (frame(136, b"x"), 1002)]:
        with connect() as s:
            upgrade(s)
            s.sendall(wire)
            expect(s, 136, struct.pack(">H", code))
            assert s.recv(1) == b""

    # Abandon incomplete inputs, then make sure the next reader starts
    # in HTTP mode with an empty parser and sees only its own bytes.
    for _ in range(8):
        with connect() as s:
            s.sendall(health + b"X-Previous: unfinished")
            s.shutdown(socket.SHUT_WR)
            assert s.recv(1) == b""
        with connect() as s:
            upgrade(s)
            s.sendall(frame(130, b"unfinished frame")[:-1])
            s.shutdown(socket.SHUT_WR)
            assert s.recv(1) == b""
        with connect() as s:
            data = os.urandom(33)
            upgrade(s, frame(130, data))
            expect(s, 130, data)

    def churn(i):
        with connect() as s:
            if i % 5 == 0:
                return  # close before the first read
            data = i.to_bytes(4, "little") + os.urandom(37)
            upgrade(s)
            s.sendall(frame(130, data))
            expect(s, 130, data)

    with ThreadPoolExecutor(max_workers=12) as pool:
        list(pool.map(churn, range(192)))

    # Give the receiver a small window and withhold reads. A separate
    # client must make progress, then all queued frames must arrive intact.
    # Text always goes through the shared output buffer. Binary may
    # instead be sent from the connection's own input buffer.
    for op in (129, 130):
        with connect() as slow, ThreadPoolExecutor(max_workers=1) as worker:
            slow.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 32768)
            slow.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 32768)
            slow.settimeout(10)
            upgrade(slow)
            payload = os.urandom(4096) if op == 130 else b"a" * 4096
            batch = b"".join(frame(op, bytes([i]) + payload[1:]) for i in range(64))
            send = worker.submit(slow.sendall, batch * 32)
            time.sleep(.05)
            assert not send.done(), "expected a blocked sender"
            with connect() as fast:
                upgrade(fast, frame(137, b"live") + frame(129, b"b" * 4096))
                expect(fast, 138, b"live")
                expect(fast, 129, b"b" * 4096)
            for i in range(2048):
                expect(slow, op, bytes([i % 64]) + payload[1:])
            send.result()


if __name__ == "__main__":
    for path in sys.argv[1:]:
        with server(path) as (addr, _):
            check(addr)
            print(path, "passed")
