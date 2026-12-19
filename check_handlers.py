"""End-to-end checks for the public wire_server API on actual sockets."""
import socket
import struct
import subprocess
import time
from contextlib import ExitStack
from pathlib import Path
from select import select

from check import expect, frame, headers, receive, server, upgrade

EXAMPLE = "bazel-bin/examples/handlers/handlers"
PROBE = "bazel-bin/tests/handlers/handler_checks"
HOST_EXAMPLE = "bazel-bin/examples/handlers/handlers_host"
HOST_PROBE = "bazel-bin/tests/handlers/checks_host"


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


def check_example(binary=EXAMPLE, backend=None):
    with server(binary, workers=backend) as (addr, _):
        # This handler distinguishes an unknown, valid target (404) from
        # a malformed request (400). Preserve the query and the next GET.
        limit = 8192 - len(get(b""))
        for target in (b"/", b"/hello?x=1", "/雪?x=茶".encode(), b"/" + b"x" * (limit - 1)):
            with connect(addr) as s:
                s.sendall(get(target) + get(b"/hello"))
                response(s, 404)
                response(s, 200, b"Hello, RattleWire!")
        with connect(addr) as s:
            s.sendall(get(b"/" + b"x" * limit))
            response(s, 400, close=True)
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
            s.sendall(frame(136, b""))
            assert s.recv(1) == b""
        # A handler without streaming keeps the original cumulative cap.
        for wire in (b"\x82\xff", b"\x81\xfe\x10\x01", frame(2, b"a" * 4096) + b"\x80\x81"):
            with connect(addr) as s:
                upgrade(s, wire, path=b"/chat")
                expect(s, 136, (1009).to_bytes(2, "big"))
        # Each socket is closed by the server and can return to the pool.
        for _ in range(16):
            with connect(addr) as s:
                s.sendall(get(b"/visit", True))
                response(s, 200, b"first", close=True)
        with connect(addr) as s:
            s.sendall(get(b"/chat"))
            response(s, 400, close=True)
    print(binary, backend or "native", "custom routing, upgrade, controls and state isolation passed")


def numbered(i):
    return i.to_bytes(4, "big") + b"*" * 4092


def native_registrations(pid):
    # Read the actual Linux epoll data field after successful registration.
    result = {}
    for entry in Path(f"/proc/{pid}/fdinfo").iterdir():
        try:
            lines = entry.read_text().splitlines()
        except FileNotFoundError:
            continue  # A retiring socket disappeared during enumeration.
        for line in lines:
            if line.startswith("tfd:"):
                fields = line.split()
                fd, key = int(fields[1]), int(fields[5], 16)
                if key:
                    assert key % 4096 == fd and key >= 4096
                    result[fd] = key
    return result


def check_native_reuse(addr, proc):
    # One worker, one client at a time. Observe the same descriptor and
    # distinct registrations across ack, timeout and abandoned assembly.
    previous = None
    for end in ("ack", "survivor", "timeout", "abort", "live"):
        with connect(addr) as s:
            upgrade(s, frame(129, b"large"))
            expect(s, 130, numbered(1))
            [(fd, key)] = native_registrations(proc.pid).items()
            if previous:
                assert previous[0] == fd and previous[1] < key, (previous, fd, key)
            previous = fd, key
            if end == "survivor":
                assert not select([s], [], [], .6)[0]  # Past the cancelled deadline.
            if end in ("ack", "timeout"):
                s.sendall(frame(129, b"close"))
                expect(s, 136, struct.pack(">H", 1008))
                if end == "ack":
                    s.sendall(frame(136, b""))
                assert s.recv(1) == b""
            elif end == "abort":
                s.sendall(frame(1, b"unfinished") + frame(137, b"hold"))
                expect(s, 138, b"hold")
            else:
                s.sendall(frame(129, b"large"))
                expect(s, 130, numbered(2))
        limit = time.monotonic() + 2
        while native_registrations(proc.pid):
            assert time.monotonic() < limit
            time.sleep(.005)


def check_timer_batch(addr, proc):
    # Cancel alternating queue entries and expire the others together.
    # Keeping all clients open rules out cleanup by client disconnect.
    fds = Path(f"/proc/{proc.pid}/fd")
    initial = len(list(fds.iterdir()))
    with ExitStack() as stack:
        peers = [stack.enter_context(connect(addr)) for _ in range(128)]
        for s in peers:
            upgrade(s)
        for s in peers:
            s.sendall(frame(129, b"close"))
        for s in peers:
            expect(s, 136, struct.pack(">H", 1008))
        for s in peers[::2]:
            s.sendall(frame(136, b""))
        for s in peers[1::4]:
            s.sendall(frame(137, b"late"))
        for s in peers[::2] + peers[1::2]:
            assert s.recv(1) == b""
        deadline = time.monotonic() + 1
        while len(list(fds.iterdir())) > initial and time.monotonic() < deadline:
            time.sleep(.005)
        assert len(list(fds.iterdir())) == initial


def check_tcp_drain(addr, proc):
    # Isolate the transport from all other connections. The read side
    # stays alive after FIN only until EOF, one buffer or the deadline.
    fds = Path(f"/proc/{proc.pid}/fd")
    for send_tail in (True, False):
        with connect(addr) as s:
            upgrade(s)
            live = len(list(fds.iterdir()))
            s.sendall(frame(129, b"hello") + frame(193, b"invalid"))
            expect(s, 129, b"hello")
            expect(s, 136, struct.pack(">H", 1002))
            assert s.recv(1) == b""
            start = time.monotonic()
            if send_tail:
                # If re-dispatched this message would panic the probe.
                s.sendall(frame(129, b"after-close").ljust(8191, b"x"))
                time.sleep(.03)
                assert len(list(fds.iterdir())) == live
                s.sendall(b"x")
            while len(list(fds.iterdir())) >= live and time.monotonic() - start < 1.5:
                time.sleep(.005)
            assert len(list(fds.iterdir())) < live
            elapsed = time.monotonic() - start
            if send_tail:
                assert elapsed < .4
            else:
                assert .4 <= elapsed < 1.5


def check_close_wait(addr):
    local = frame(129, b"close")
    reason = struct.pack(">H", 1008)
    ack = frame(136, reason + "再見".encode())

    # A split reply and other in-flight frames cannot call the handler,
    # generate a Pong, or lead to a second Close.
    with connect(addr) as s:
        upgrade(s, local)
        expect(s, 136, reason)
        s.sendall(frame(129, b"after-close") + frame(137, b"late") +
                  frame(130, b"x" * 65536) + ack[:-1])
        assert not select([s], [], [], .04)[0]
        s.sendall(ack[-1:])
        assert select([s], [], [], .35)[0] and s.recv(1) == b""

    # Initiation in on_chunk can leave masked payload on the wire.
    # The last six bytes look exactly like an empty masked Close.
    with connect(addr) as s:
        upgrade(s, b"\x82\xfe\x10\x06" + bytes(4) + b"\x01" * 4096)
        expect(s, 136, reason)
        s.sendall(b"\x88\x80" + bytes(4))
        assert not select([s], [], [], .04)[0]
        s.sendall(ack)
        assert select([s], [], [], .35)[0] and s.recv(1) == b""

    # Bad acknowledgement and peer EOF both retire their timers.
    for bad in (b"\x88\x00", frame(136, b"\x03\xe8\xff"), None):
        with connect(addr) as s:
            upgrade(s, local)
            expect(s, 136, reason)
            if bad is None:
                s.shutdown(socket.SHUT_WR)
            else:
                s.sendall(bad)
            assert select([s], [], [], .35)[0] and s.recv(1) == b""

    # Deadlines are absolute. A trickle of frames cannot extend a wait,
    # and a cancelled timer cannot expire a reused descriptor.
    with connect(addr) as silent, connect(addr) as active:
        upgrade(silent, local)
        expect(silent, 136, reason)
        start = time.monotonic()
        with connect(addr) as cancelled:
            upgrade(cancelled, local)
            expect(cancelled, 136, reason)
            upgrade(active, local)
            expect(active, 136, reason)
            cancelled.sendall(ack)
            assert cancelled.recv(1) == b""
        with connect(addr) as live:
            upgrade(live)
            for _ in range(3):
                assert not select([silent, active], [], [], .09)[0]
                active.sendall(frame(129, b"after-close"))
            assert silent.recv(1) == b""
            assert .4 <= time.monotonic() - start < 1.5
            assert select([active], [], [], .16)[0] and active.recv(1) == b""
            live.sendall(frame(137, b"live"))
            expect(live, 138, b"live")


def check_callback_trace(addr):
    def entry(tag, data):
        return struct.pack(">BHBB", tag, len(data), data[0] if data else 0, data[-1] if data else 0)

    # 0x10 text or 0x20 binary, plus 4 for a chunk, 2 for first and 1 for last.
    prefix = b"a" * 4095
    scalar = "🌙".encode()
    second = scalar + b"b" * 4092
    binary = b"x" * 4096 + b"y" * 4096 + b"z"
    with connect(addr) as s:
        upgrade(s)
        for forward in (False, True, False):
            s.sendall(frame(129, b"trace-forward" if forward else b"trace") +
                      frame(129, b"single") + frame(130, b"raw") +
                      frame(1, b"") + frame(128, b"") +
                      frame(2, b"p") + frame(128, b"q") +
                      frame(1, prefix + scalar[:1]) + frame(137, b"held"))
            if forward:
                expect(s, 130, b"raw")
                expect(s, 130, b"pq")
            expect(s, 138, b"held")
            # Promote with a partial scalar. An empty continuation and
            # controls must not repeat the already delivered first chunk.
            s.sendall(frame(0, scalar[1:]) + frame(0, b"") + frame(138, b"skip") +
                      frame(137, b"resume"))
            expect(s, 138, b"resume")
            s.sendall(frame(0, b"b" * 4092 + b"c") + frame(128, b"") +
                      frame(130, binary) + frame(1, b"en") + frame(128, b"d") +
                      frame(129, b"report"))
            expected = (entry(0x10, b"single") + (b"" if forward else entry(0x20, b"raw")) +
                        entry(0x10, b"") + (b"" if forward else entry(0x20, b"pq")) +
                        entry(0x16, prefix) + entry(0x14, second) + entry(0x15, b"c") +
                        entry(0x26, binary[:4096]) + entry(0x24, binary[4096:8192]) +
                        entry(0x25, b"z") + entry(0x10, b"end"))
            expect(s, 130, expected)


def check_probe(workers, port=None, binary=PROBE):
    with server(binary, workers=workers, mode=None if port is None else str(port)) as (addr, proc):
        if port:
            assert addr[1] == port
        if binary == PROBE and workers == 1:
            check_native_reuse(addr, proc)
        check_timer_batch(addr, proc)
        check_tcp_drain(addr, proc)
        check_close_wait(addr)
        check_callback_trace(addr)
        for route in (b"/error", b"/oversize"):
            with connect(addr) as s:
                s.sendall(get(b"/first") + get(route) + get(b"/never"))
                response(s, 200, b"/first")
                response(s, 500, close=True)
        with connect(addr) as s:
            upgrade(s, frame(1, b"la") + frame(137, b"first"))
            expect(s, 138, b"first")
            s.sendall(frame(128, b"rge") + frame(2, b"abc") + frame(128, b"def") +
                      frame(129, b"large"))
            expect(s, 130, numbered(1))
            expect(s, 130, b"bcdef")
            expect(s, 130, numbered(2))
        with connect(addr) as s:
            upgrade(s)
            text = b"a" * 4095 + "👋".encode() + b"b" * 4901
            s.sendall(frame(129, text) + frame(129, b"count") +
                      frame(1, text[:1]) + frame(128, text[1:5000]) + frame(129, b"count"))
            expect(s, 130, struct.pack(">II", 9000, 1))
            expect(s, 130, struct.pack(">II", 5000, 2))
        for wire, code in ((frame(130, b"\x01" * 4097), 1008),
                           (frame(130, b"a" * 4097), 1011),
                           (frame(2, b"z") + b"\x80\xfe\x23\x28", 1009)):
            with connect(addr) as s:
                upgrade(s, wire)
                if code == 1011:
                    expect(s, 2, b"a" * 4096)
                expect(s, 136, code.to_bytes(2, "big"))
                if code == 1008:
                    s.sendall(frame(136, b""))
                assert s.recv(1) == b""
        for text in (b"error", b"oversize", b"bad-code"):
            with connect(addr) as s:
                upgrade(s)
                s.sendall(frame(130, b"abc") + frame(129, text))
                expect(s, 130, b"bc")
                expect(s, 136, (1011).to_bytes(2, "big"))
                if text == b"bad-code":
                    s.sendall(frame(136, b""))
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
            # Alternate complete and fragmented requests across flushes.
            large = frame(129, b"large") + frame(1, b"la") + frame(128, b"rge")
            # Interleave three-window streams. Read the handler's cumulative
            # callback serial after each stream, including across blocked writes.
            window = b"*" * 4096
            stream = frame(130, window * 2 + b"*") + frame(129, b"count")
            slow.sendall((large * 64 + stream) * 16 + partial[:3])
            time.sleep(.05)
            with connect(addr) as fast:
                fast.sendall(get(b"/large", True))
                response(fast, 200, numbered(1), close=True)
            serial = 0
            for _ in range(16):
                for _ in range(128):
                    serial += 1
                    expect(slow, 130, numbered(serial))
                expect(slow, 2, window)
                expect(slow, 0, window)
                expect(slow, 128, b"*")
                serial += 3
                expect(slow, 130, struct.pack(">II", 8193, serial))
            slow.sendall(partial[3:])
            expect(slow, 129, b"last")

        # Drain earlier output before Close, then ignore even valid frames.
        # "after-close" panics in the handler if dispatch resumes by mistake.
        reason = struct.pack(">H", 1000) + "再見".encode()
        trailer = frame(129, b"after-close") + frame(137, b"late") + frame(136, b"")
        for terminal, expected in (
            (frame(136, reason), reason),
            (frame(129, b"close"), struct.pack(">H", 1008)),
            (frame(129, b"bad-code"), struct.pack(">H", 1011)),
            (frame(193, b"invalid"), struct.pack(">H", 1002)),
            (frame(136, b"\x03\xe8\xff"), struct.pack(">H", 1007)),
        ):
            with connect(addr) as closing:
                closing.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 32768)
                upgrade(closing)
                closing.sendall(frame(129, b"large") * 2048 + terminal + trailer)
                time.sleep(.03)
                for serial in range(1, 2049):
                    expect(closing, 130, numbered(serial))
                expect(closing, 136, expected)
                assert closing.recv(1) == b""

        # A Close can interrupt an unfinished fragmented message.
        with connect(addr) as closing:
            upgrade(closing, frame(1, b"incomplete") + frame(136, b"") + trailer)
            expect(closing, 136, b"")
            assert closing.recv(1) == b""

        # Abandon a connection with replies in flight. Wait for teardown so
        # the next accept can reuse the same descriptor and handler slot.
        fds = Path(f"/proc/{proc.pid}/fd")
        with connect(addr) as abandoned:
            abandoned.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 8192)
            abandoned.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
            upgrade(abandoned)
            abandoned.sendall(frame(129, b"large") * 2048)
            expect(abandoned, 130, numbered(1))
            live = len(list(fds.iterdir()))
        deadline = time.monotonic() + 5
        while len(list(fds.iterdir())) >= live and time.monotonic() < deadline:
            time.sleep(.01)
        assert len(list(fds.iterdir())) < live
        with connect(addr) as incomplete:
            upgrade(incomplete, frame(2, b"discard") + frame(137, b"ready"))
            expect(incomplete, 138, b"ready")
            live = len(list(fds.iterdir()))
        deadline = time.monotonic() + 5
        while len(list(fds.iterdir())) >= live and time.monotonic() < deadline:
            time.sleep(.01)
        assert len(list(fds.iterdir())) < live
        with connect(addr) as next_peer:
            upgrade(next_peer, frame(128, b"stray"))
            expect(next_peer, 136, (1002).to_bytes(2, "big"))
        with connect(addr) as fresh:
            fresh.sendall(get(b"/large", True))
            response(fresh, 200, numbered(1), close=True)
    print(binary, workers, "batching, backpressure, reset and failures passed")


if __name__ == "__main__":
    check_example()
    for n in (0, 65):
        subprocess.run([PROBE, str(n), "0"], check=True, timeout=5)
    with server(PROBE, workers=1, mode="0") as (addr, _):
        port = addr[1]
        # A busy port distinguishes validation before bind from AddrInUse.
        for size in (0, 8191, 8208, 8257, 2**64 - 1):
            subprocess.run([PROBE, "1", str(port), str(size)], check=True, timeout=5)
    with server(PROBE, workers=2, mode="0", extra_args=["8256"]) as (addr, proc):
        check_tcp_drain(addr, proc)
        check_callback_trace(addr)
    check_probe(1, port)
    check_probe(4, 0)
    for backend in ("epoll", 1, 64, 256):
        check_example(HOST_EXAMPLE, backend)
        check_probe(backend, binary=HOST_PROBE)
