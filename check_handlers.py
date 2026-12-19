"""End-to-end checks for the public wire_server API on actual sockets."""
import socket
import subprocess
import time

from check import expect, frame, headers, receive, server, upgrade

EXAMPLE = "bazel-bin/examples/handlers/handlers"
PROBE = "bazel-bin/tests/handlers/handler_checks"


def connect(addr):
    return socket.create_connection(addr, timeout=8)


def get(target, close=False):
    request = b"GET " + target + b" HTTP/1.1\r\nHost: localhost\r\n"
    return request + (b"Connection: close\r\n" if close else b"") + b"\r\n"


def response(sock, status, body=b"", close=False):
    raw = headers(sock)
    assert raw.startswith(b"HTTP/1.1 %d " % status), raw
    assert b"Content-Length: %d\r\n" % len(body) in raw, raw
    assert (b"Connection: close\r\n" in raw) == close, raw
    assert receive(sock, len(body)) == body
    if close:
        assert sock.recv(1) == b""


def check_example(binary=EXAMPLE):
    with server(binary) as (addr, _):
        with connect(addr) as s:
            s.sendall(get(b"/hello") + get(b"/missing") + get(b"/visit") * 2)
            response(s, 200, b"Hello, RattleWire!")
            response(s, 404)
            response(s, 200, b"first")
            response(s, 200, b"again")
            upgrade(s, frame(129, b"visit"), split=True, path=b"/chat")
            expect(s, 129, b"returning")
            # A live second socket has independent state.
            with connect(addr) as other:
                upgrade(other, frame(129, b"visit"), path=b"/chat")
                expect(other, 129, b"new")
            s.sendall(frame(129, b"quiet") + frame(137, b"alive") +
                      frame(129, b"hello") + frame(130, b"binary"))
            expect(s, 138, b"alive")
            expect(s, 129, b"welcome")
            expect(s, 130, b"binary")
            s.sendall(frame(129, b"bye") + frame(129, b"ignored"))
            expect(s, 136, (1000).to_bytes(2, "big"))
            assert s.recv(1) == b""
        # Each socket is closed by the server and can return to the pool.
        for _ in range(16):
            with connect(addr) as s:
                s.sendall(get(b"/visit", True))
                response(s, 200, b"first", close=True)
        with connect(addr) as s:
            s.sendall(get(b"/chat"))
            response(s, 400, close=True)
    print(binary, "custom routing, upgrade, controls and state isolation passed")


def numbered(i):
    return i.to_bytes(4, "big") + b"*" * 4092


def check_probe(workers, port):
    with server(PROBE, workers=workers, mode=str(port)) as (addr, _):
        if port:
            assert addr[1] == port
        for route in (b"/error", b"/oversize"):
            with connect(addr) as s:
                s.sendall(get(b"/first") + get(route) + get(b"/never"))
                response(s, 200, b"/first")
                response(s, 500, close=True)
        for text in (b"error", b"oversize", b"bad-code"):
            with connect(addr) as s:
                upgrade(s)
                s.sendall(frame(130, b"abc") + frame(129, text))
                expect(s, 130, b"bc")
                expect(s, 136, (1011).to_bytes(2, "big"))
                assert s.recv(1) == b""
        with connect(addr) as s:
            # The 16 KiB output buffer fills several times in one read.
            s.sendall(get(b"/large") * 20 + get(b"/last", True))
            for i in range(1, 21):
                response(s, 200, numbered(i))
            response(s, 200, b"/last", close=True)
        with connect(addr) as slow:
            slow.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 32768)
            upgrade(slow)
            # Back up 8 MiB of replies, then resume without another input event.
            partial = frame(129, b"last")
            slow.sendall(b"".join(frame(129, b"large") for _ in range(2048)) + partial[:3])
            time.sleep(.05)
            with connect(addr) as fast:
                fast.sendall(get(b"/large", True))
                response(fast, 200, numbered(1), close=True)
            for i in range(1, 2049):
                expect(slow, 130, numbered(i))
            slow.sendall(partial[3:])
            expect(slow, 129, b"last")
    print(PROBE, workers, "workers, batching, backpressure and failures passed")


if __name__ == "__main__":
    check_example()
    for n in (0, 65):
        subprocess.run([PROBE, str(n), "0"], check=True, timeout=5)
    with server(PROBE, workers=1, mode="0") as (addr, _):
        port = addr[1]
    check_probe(1, port)
    check_probe(4, 0)
