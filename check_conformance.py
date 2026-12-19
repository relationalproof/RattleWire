"""Executable compatibility cases for the supported HTTP and WebSocket subset."""
import base64
import hashlib
import http.client
import random
import shutil
import socket
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from itertools import product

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
    # A larger receive buffer can hold the complete terminator one byte
    # beyond the HTTP budget. Both inputs must fail at the same limit.
    for ending in (b"a\r\n\r", b"a\r\n\r\n"):
        with connect(addr) as s:
            s.sendall(exact[:-4] + ending)
            assert headers(s).startswith(b"HTTP/1.1 400 ")

    with connect(addr) as s:
        request = WS.replace(b": websocket", b": example,\tWebSocket")
        s.sendall(request + b"\r\n" + frame(137, b"ready"))
        response = headers(s)
        assert response.startswith(b"HTTP/1.1 101 ")
        assert b"Sec-WebSocket-Accept: s3pPLMBiTxaQ9kYGzzhZRbK+xOo=\r\n" in response
        expect(s, 138, b"ready")


def request_line_cases(addr):
    healthy = HEALTH + b"\r\n"
    # Keep the first response and stop before the request after the error.
    for line in (b"get /health HTTP/1.1", b"GET  /health HTTP/1.1", b"GET /health  HTTP/1.1",
                 b"GET /health HTTP/1.0", b"GET /health HTTP/1.1 ", b"GET * HTTP/1.1",
                 b"GET http://example.org/ HTTP/1.1", b"GET /x\t HTTP/1.1",
                 b"GET /x\x7f HTTP/1.1", b"GET /x\x00 HTTP/1.1", b"GET /x\xc0\xaf HTTP/1.1",
                 b"GET /x\xe2\x98 HTTP/1.1", b"GET /x\ny HTTP/1.1"):
        with connect(addr) as s:
            s.sendall(healthy + line + b"\r\nHost: local\r\n\r\n" + healthy)
            assert headers(s).startswith(b"HTTP/1.1 200 ")
            assert receive(s, 2) == b"ok"
            assert headers(s).startswith(b"HTTP/1.1 400 "), line
            assert s.recv(1) == b"", line


def field_cases(addr):
    # A malformed or blocked field anywhere in the block prevents the
    # upgrade. A later, pipelined request must not get a reply.
    lines = WS.rstrip(b"\r\n").split(b"\r\n")
    for bad in (b"CoNtEnT-LeNgTh: 0", b"tRaNsFeR-EnCoDiNg: identity", b": empty",
                b"X : space", b"MissingColon", b"X: \x0cvalue", b"X: value\x0b",
                b"X: \x00", b"X: a\nb", b"X: a\rb"):
        for slot in range(1, len(lines) + 1):
            request = b"\r\n".join(lines[:slot] + [bad] + lines[slot:])
            with connect(addr) as s:
                s.sendall(request + b"\r\n\r\n" + HEALTH + b"\r\n")
                assert headers(s).startswith(b"HTTP/1.1 400 "), (slot, bad)
                assert s.recv(1) == b"", (slot, bad)

    # Compare the same list encoded on one line or split over two lines.
    # The independent oracle works on the chosen items before serialization.
    choices = (b"", b"\t", b" xx ", b" UpGrAdE\t", b"\tclOSe ", b"WeBsOcKeT",
               b"xupgrade", b"closed", b"websocket/2", b"up grade")
    for name, original, needed in ((b"Connection", b"upgrade", b"upgrade"),
                                    (b"Upgrade", b"websocket", b"websocket")):
        for left, right in product(choices, repeat=2):
            words = {item.strip(b" \t").lower() for item in (left, right)}
            eligible = needed in words and not (name == b"Connection" and b"close" in words)
            for delimiter in (b",", b"\r\n" + name.swapcase() + b":"):
                request = WS.replace(name + b": " + original, name + b":" + left + delimiter + right)
                with connect(addr) as s:
                    s.sendall(request + b"\r\n")
                    expected = b"HTTP/1.1 101 " if eligible else b"HTTP/1.1 400 "
                    assert headers(s).startswith(expected), request
                    if not eligible:
                        assert s.recv(1) == b"", request


def ordinary_get_cases(addr):
    # /ws also returns 400 when the handler cannot upgrade. Use /health
    # to observe parser acceptance independently of that routing choice.
    good = b"dGhlIHNhbXBsZSBub25jZQ=="
    versions = (None, b"", b"12", b"13")
    keys = (None, b"", b"invalid", good)
    for upgrade, connection, close, version, key in product(
            (False, True), (False, True), (False, True), versions, keys):
        request = HEALTH
        if upgrade:
            request += b"Upgrade: websocket\r\n"
        if connection:
            request += b"Connection: upgrade\r\n"
        if close:
            request += b"Connection: close\r\n"
        if version is not None:
            request += b"Sec-WebSocket-Version: " + version + b"\r\n"
        if key is not None:
            request += b"Sec-WebSocket-Key: " + key + b"\r\n"
        candidate = upgrade and connection and not close and version == b"13"
        with connect(addr) as s:
            s.sendall(request + b"\r\n")
            response = headers(s)
            if candidate and key != good:
                assert response.startswith(b"HTTP/1.1 400 "), (request, response)
                assert s.recv(1) == b""
            else:
                assert response.startswith(b"HTTP/1.1 200 "), (request, response)
                assert receive(s, 2) == b"ok"
                if close:
                    assert s.recv(1) == b""
                else:
                    s.sendall(HEALTH + b"\r\n")
                    assert headers(s).startswith(b"HTTP/1.1 200 ")
                    assert receive(s, 2) == b"ok"


def handshake_cases(addr):
    # Sweep all subsets of the five required fields, with and without
    # Connection: close. The reference handler asks to upgrade every /ws.
    start, *fields = WS.rstrip(b"\r\n").split(b"\r\n")
    assert len(fields) == 5
    sample = b"dGhlIHNhbXBsZSBub25jZQ=="
    prefix = (b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
              b"Connection: Upgrade\r\nSec-WebSocket-Accept: ")
    expected = prefix + b"s3pPLMBiTxaQ9kYGzzhZRbK+xOo=\r\n\r\n"

    def reject(request):
        with connect(addr) as s:
            s.sendall(request + b"\r\n")
            assert headers(s).startswith(b"HTTP/1.1 400 "), request
            assert s.recv(1) == b"", request

    for mask in range(64):
        lines = [start] + [line for i, line in enumerate(fields) if mask & (1 << i)]
        if mask & 32:
            lines.append(b"Connection: close")
        request = b"\r\n".join(lines) + b"\r\n"
        if mask == 31:
            with connect(addr) as s:
                s.sendall(request + b"\r\n")
                assert headers(s) == expected
        else:
            reject(request)

    for field in (b"hOsT: localhost", b"sec-websocket-key: " + sample,
                  b"sec-websocket-version: 13", b"Connection: ClOsE"):
        reject(start + b"\r\n" + field + WS[len(start):])
    for version in (b"", b"013", b"13, 8", b"13.0", b"12", b"14"):
        reject(WS.replace(b"Version: 13", b"Version: " + version))
    for key in (sample[1:], sample + b"=", sample[:-3] + b"R==", b"=" * 24):
        reject(WS.replace(sample, key))
    reject(WS.replace(b": websocket", b": xwebsocket"))
    reject(WS.replace(b": upgrade", b": upgrades"))
    reject(WS.replace(b": upgrade", b": upgrade, CLOSE"))

    # Rotate the alphabet so each full sextet sees all 64 possibilities.
    # Each request arrives between a persistent GET and a masked Ping.
    alphabet = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
    request = WS.replace(b"Upgrade: websocket", b"Upgrade: other\r\nuPgrade: \tWebSocket")
    request = request.replace(b"Connection: upgrade", b"Connection: keep-alive\r\nConnection: a, UpGrAdE")
    request = request.replace(b"Version: 13", b"Version:\t13 \t")
    for i in range(64):
        key = (alphabet * 2)[i:i+21] + bytes([b"AQgw"[i % 4]]) + b"=="
        assert base64.b64encode(base64.b64decode(key, validate=True)) == key
        digest = hashlib.sha1(key + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest()
        with connect(addr) as s:
            s.sendall(HEALTH + b"\r\n" + request.replace(sample, key) + b"\r\n" + frame(137, key))
            assert headers(s).startswith(b"HTTP/1.1 200 ")
            assert receive(s, 2) == b"ok"
            assert headers(s) == prefix + base64.b64encode(digest) + b"\r\n\r\n", key
            expect(s, 138, key)


def websocket_cases(addr):
    # Sweep FIN, all reserved bits and every opcode with an empty payload.
    for first in range(256):
        with connect(addr) as s:
            upgrade(s, frame(first, b"") + frame(137, b"next"))
            if first in (1, 2):
                expect(s, 138, b"next")
                s.sendall(frame(128, b""))
                expect(s, first + 128, b"")
                continue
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

    # Preserve earlier replies when the next frame has RSV1 set.
    # No control frame or application data after the error may be dispatched.
    # The larger trailer leaves unread bytes beyond the 8 KiB receive
    # buffer. Require the same orderly end to the reply stream.
    for trailer in (frame(137, b"ignored"), frame(130, b"x" * 16000)):
        with connect(addr) as s:
            upgrade(s)
            text = b"Hello, world!"
            s.sendall(frame(129, text) + frame(193, text) + trailer)
            expect(s, 129, text)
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


def fragmented_cases(addr):
    # Ping and Pong do not consume data sequence numbers or complete text.
    with connect(addr) as s, connect(addr) as other:
        upgrade(s, frame(1, b"\xf0") + frame(137, b"pause"))
        expect(s, 138, b"pause")
        upgrade(other, frame(2, b"a") + frame(137, b"other"))
        expect(other, 138, b"other")
        s.sendall(frame(0, b"") + frame(138, b"silent") + frame(0, b"\x9f\x91") +
                  frame(128, b"\x8b") + frame(130, b"next"))
        expect(s, 129, "👋".encode())
        expect(s, 130, b"next")
        other.sendall(frame(128, b"b"))
        expect(other, 130, b"ab")

    # Each piece has its own mask. Exercise cumulative length and a
    # following standalone message even when the read buffer wraps.
    with connect(addr) as s:
        upgrade(s)
        data = bytes(range(256)) * 16
        s.sendall(frame(2, data[:125]) + frame(0, data[125:251]) +
                  frame(0, data[251:]) + frame(128, b"") + frame(130, data))
        expect(s, 130, data)
        expect(s, 130, data)
        s.sendall(frame(1, b"") + frame(0, b"x") * 4096 + frame(128, b""))
        expect(s, 129, b"x" * 4096)

    with connect(addr) as s:
        upgrade(s, frame(2, b"partial") + frame(136, b"\x03\xe8") + frame(128, b"ignored"))
        expect(s, 136, b"\x03\xe8")
        assert s.recv(1) == b""

    # Fail as soon as a size or a UTF-8 prefix is known to be invalid,
    # even before the rest of the offending frame arrives.
    opening = frame(1, b"a")
    for wire, code in [
        (opening + frame(2, b"nested"), 1002),
        (opening + frame(129, b"nested"), 1002),
        (opening + frame(130, b"nested"), 1002),
        (opening + frame(128, b"unmasked", False), 1002),
        (opening + frame(9, b"ping"), 1002),
        (opening + b"\x80\xfe\x00\x7d", 1002),
        (opening + b"\x80\xff" + (65536).to_bytes(8, "big"), 1009),
        (frame(2, b"a" * 4096) + b"\x00\xfe\xf0\x01", 1009),
        (frame(1, b"\xf0\x9f") + frame(128, b""), 1007),
        (frame(1, b"\xe0") + frame(0, b"\x80\x80"), 1007),
        (frame(1, b"\xf4") + frame(128, b"\x90abc")[:-3], 1007),
        (frame(1, b"x\xffabc")[:-3], 1007),
    ]:
        with connect(addr) as s:
            upgrade(s, wire)
            expect(s, 136, code.to_bytes(2, "big"))
            assert s.recv(1) == b""


def streaming_cases(addr):
    with connect(addr) as s:
        upgrade(s)
        rng = random.Random(4096)
        for size in (4097, 8192, 8193, 65535, 65536):
            data = rng.randbytes(size)
            s.sendall(frame(130, data) + frame(129, b"next"))
            for offset in range(0, size, 4096):
                op = 2 if offset == 0 else (128 if offset + 4096 >= size else 0)
                expect(s, op, data[offset:offset + 4096])
            expect(s, 129, b"next")

        # Require a response before the final input, including a scalar
        # split across TCP reads, frames and the first output window.
        prefix = b"a" * 4095
        wire = frame(1, prefix + b"\xf0\x9f")
        s.sendall(wire[:-1])
        expect(s, 1, prefix)
        s.sendall(wire[-1:] + frame(137, b"mid") + frame(0, b"\x91") +
                  frame(138, b"skip") + frame(128, b"\x8b"))
        expect(s, 138, b"mid")
        expect(s, 128, "👋".encode())

        # A full initial buffer promotes on the next frame's header.
        s.sendall(frame(2, b"x" * 4096) + frame(128, b"y" * 61440))
        expect(s, 2, b"x" * 4096)
        for _ in range(14):
            expect(s, 0, b"y" * 4096)
        expect(s, 128, b"y" * 4096)

    for suffix, code in [
        (frame(128, b"\xff"), 1007),
        (frame(128, b"\xf0"), 1007),
        (frame(130, b"new"), 1002),
        (b"\x80\xfe\xf0\x00", 1009),
        (frame(136, b"\x03\xe8"), 1000),
    ]:
        with connect(addr) as s:
            upgrade(s, frame(1, b"a" * 4097))
            expect(s, 1, b"a" * 4096)
            s.sendall(suffix)
            expect(s, 136, code.to_bytes(2, "big"))
            assert s.recv(1) == b""

    for length, code in ((65535, 1002), (65537, 1009), (2**63 - 1, 1009), (2**63, 1002)):
        with connect(addr) as s:
            upgrade(s, b"\x82\xff" + length.to_bytes(8, "big"))
            expect(s, 136, code.to_bytes(2, "big"))


def scalar_windows(addr):
    # End a full Assembly inside each possible width of scalar, promote
    # on a continuation and force another empty continuation before FIN.
    rng = random.Random(1007)
    with connect(addr) as s:
        upgrade(s)
        for scalar in ("é".encode(), "文".encode(), "🌙".encode()):
            for split in range(1, len(scalar)):
                prefix = b"a" * (4096 - split)
                suffix = bytes(rng.randrange(32, 127) for _ in range(65536 - len(prefix) - len(scalar)))
                body = prefix + scalar + suffix
                s.sendall(frame(1, body[:4096]) + frame(137, b"before"))
                expect(s, 138, b"before")
                s.sendall(frame(0, b"") + frame(0, scalar[split:]) +
                          frame(138, b"ignored") + frame(137, b"after"))
                expect(s, 1, prefix)
                expect(s, 138, b"after")
                s.sendall(frame(0, suffix) + frame(128, b"") + frame(129, b"reset"))
                for start in range(len(prefix), len(body), 4096):
                    op = 128 if start + 4096 >= len(body) else 0
                    expect(s, op, body[start:start + 4096])
                expect(s, 129, b"reset")

    # The first continuation makes completion impossible even before FIN.
    for lead, invalid in [(0xe0, 0x9f), (0xed, 0xa0), (0xf0, 0x8f), (0xf4, 0x90)]:
        with connect(addr) as s:
            upgrade(s, frame(1, b"a" * 4095 + bytes([lead])) + frame(137, b"held"))
            expect(s, 138, b"held")
            s.sendall(frame(0, bytes([invalid])))
            expect(s, 1, b"a" * 4095)
            expect(s, 136, (1007).to_bytes(2, "big"))
            assert s.recv(1) == b""


def blocked_stream(addr):
    # Keep the server's output blocked across many window boundaries.
    # An independent peer must progress while this one withholds reads.
    rng = random.Random(8209)
    requests = bytearray()
    replies = []
    for i in range(128):
        payload = bytes([i]) + rng.randbytes(65535)
        requests.extend(frame(130, payload))
        replies.append(b"".join(frame(2 if j == 0 else 128 if j == 15 else 0,
                                      payload[j * 4096:(j + 1) * 4096], False)
                                 for j in range(16)))
    with connect(addr) as slow, ThreadPoolExecutor(max_workers=1) as worker:
        slow.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 32768)
        slow.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 32768)
        slow.settimeout(15)
        upgrade(slow)
        send = worker.submit(slow.sendall, requests)
        time.sleep(.05)
        assert not send.done(), "expected a blocked sender"
        with connect(addr) as other:
            upgrade(other, frame(137, b"live") + frame(130, b"independent"))
            expect(other, 138, b"live")
            expect(other, 130, b"independent")
        for reply in replies:
            assert receive(slow, len(reply)) == reply
        send.result()
        slow.sendall(frame(137, b"end"))
        expect(slow, 138, b"end")


def mixed_streams(addr):
    # The oracle knows only message bytes, kind and Ping order. No
    # assumptions about where the server will split a text window.
    rng = random.Random(65536)
    with connect(addr) as s:
        upgrade(s)
        for i in range(24):
            kind = 1 + i % 2
            if kind == 1:
                body = "a文🌙é!".encode() * rng.randrange(400, 5900)
            else:
                body = rng.randbytes(rng.randrange(4097, 65537))
            cuts = [0] + sorted(rng.randrange(len(body) + 1) for _ in range(12)) + [len(body)]
            wire = bytearray()
            for j, (start, end) in enumerate(zip(cuts, cuts[1:])):
                op = kind if j == 0 else (128 if j == 12 else 0)
                wire.extend(frame(op, body[start:end]))
                if j in (2, 8):
                    wire.extend(frame(137, bytes([j])))
            offset = 0
            while offset < len(wire):
                end = offset + rng.randrange(1, 5100)
                s.sendall(wire[offset:end])
                offset = end
            pongs = []
            result = bytearray()
            for _ in range(20):
                op, size = receive(s, 2)
                assert size <= 126
                if size == 126:
                    size = int.from_bytes(receive(s, 2), "big")
                    assert 126 <= size <= 4096
                payload = receive(s, size)
                if op == 138:
                    pongs.append(payload)
                    continue
                assert op in ((kind,) if not result else (0, 128))
                if kind == 1:
                    payload.decode("utf-8")
                result.extend(payload)
                if op & 128:
                    break
            else:
                raise AssertionError("missing final continuation")
            assert result == body and pongs == [b"\x02", b"\x08"]


def mixed_messages(addr):
    # Generate the expected replies from complete messages, independently
    # of fragment lengths and write boundaries. Include empty continuations.
    rng = random.Random(6455)
    with connect(addr) as s:
        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        upgrade(s)
        for _ in range(8):
            wire = bytearray()
            expected = bytearray()
            for index in range(16):
                text = index % 2 == 0
                if text:
                    body = "分片🌙".encode() * rng.randrange(300)
                else:
                    body = rng.randbytes(rng.randrange(4097))
                cuts = [0] + sorted(rng.randrange(len(body) + 1)
                                    for _ in range(rng.randrange(1, 9))) + [len(body)]
                for i, (start, end) in enumerate(zip(cuts, cuts[1:])):
                    final = i == len(cuts) - 2
                    opcode = (1 if text else 2) if i == 0 else (128 if final else 0)
                    wire.extend(frame(opcode, body[start:end]))
                    if not final and rng.randrange(3) == 0:
                        token = rng.randbytes(7)
                        wire.extend(frame(137, token))
                        expected.extend(frame(138, token, False))
                expected.extend(frame(129 if text else 130, body, False))
            offset = 0
            while offset < len(wire):
                end = offset + rng.randrange(1, 2300)
                s.sendall(wire[offset:end])
                offset = end
            assert receive(s, len(expected)) == expected


def run(servers):
    node = shutil.which("node")
    if node and subprocess.check_output(
            [node, "-p", "typeof WebSocket"], text=True, timeout=5).strip() != "function":
        node = None
    if not node:
        print("Skipping independent WebSocket client (need Node.js with built-in WebSocket)")
    for binary, mode in servers:
        with server(binary, workers=mode) as (addr, _):
            http_cases(addr)
            request_line_cases(addr)
            field_cases(addr)
            ordinary_get_cases(addr)
            handshake_cases(addr)
            websocket_cases(addr)
            fragmented_cases(addr)
            streaming_cases(addr)
            scalar_windows(addr)
            mixed_streams(addr)
            blocked_stream(addr)
            mixed_messages(addr)
            if node:
                subprocess.run([node, "tests/interop.mjs", str(addr[1])], check=True, timeout=10)
            print(binary, mode or "native", "compatibility cases passed", flush=True)


if __name__ == "__main__":
    run(SERVERS)
