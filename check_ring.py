"""Exercise both I/O loops on real sockets and check descriptor reclamation."""
import json
import os
import socket
import subprocess
import time
from contextlib import ExitStack
from pathlib import Path

from check import check, expect, frame, server, upgrade

BINARY = "bazel-bin/ws_ring"


def burst(addr):
    with ExitStack() as stack:
        clients = []
        for i in range(256):
            s = stack.enter_context(socket.create_connection(addr, timeout=5))
            upgrade(s)
            clients.append((s, i.to_bytes(2, "big") + os.urandom(62)))
        for s, data in clients:
            s.sendall(frame(130, data))
        for s, data in reversed(clients):
            expect(s, 130, data)


def all_lengths(addr):
    with socket.create_connection(addr, timeout=5) as s:
        upgrade(s)
        for start in range(0, 4097, 8):
            group = [os.urandom(n) for n in range(start, min(4097, start + 8))]
            s.sendall(b"".join(frame(130, data) for data in group))
            for data in group:
                expect(s, 130, data)


def load_smoke(addr):
    for size in (0, 64):
        for options in (["-batch", "8"], ["-reconnect"]):
            cmd = ["build/load", "-port", str(addr[1]), "-c", "2", "-time", "100ms",
                   "-size", str(size), *options]
            row = json.loads(subprocess.check_output(cmd, timeout=10))
            assert row["count"] == row["batches"] * row["batch"] > 0
            assert 0 < row["p50_us"] <= row["p95_us"] <= row["p99_us"]


def drain_timeout(addr, fds, initial):
    # Keep the sending half open after receiving FIN. The driver must
    # wake its outstanding receive and retire the fd on its deadline.
    with socket.create_connection(addr, timeout=3) as s:
        upgrade(s)
        s.sendall(frame(193, b"bad") + frame(137, b"ignored"))
        expect(s, 136, (1002).to_bytes(2, "big"))
        assert s.recv(1) == b""
        assert len(list(fds.iterdir())) > len(initial)
        deadline = time.monotonic() + 3
        while len(list(fds.iterdir())) > len(initial) and time.monotonic() < deadline:
            time.sleep(.01)
        assert sorted(os.readlink(p) for p in fds.iterdir()) == initial
    with socket.create_connection(addr, timeout=3) as fresh:
        upgrade(fresh, frame(130, b"fresh"))
        expect(fresh, 130, b"fresh")


def run(binary, modes):
    for args in (["0"], ["257"], ["bad"], ["64", "1"]):
        result = subprocess.run([binary, *args], capture_output=True, timeout=5)
        assert result.returncode == 2 and b"usage:" in result.stderr
    for mode in modes:
        with server(binary, workers=mode) as (addr, proc):
            fds = Path(f"/proc/{proc.pid}/fd")
            initial = sorted(os.readlink(p) for p in fds.iterdir())
            expected = "eventpoll" if mode == "epoll" else "io_uring"
            assert f"anon_inode:[{expected}]" in initial, initial
            drain_timeout(addr, fds, initial)
            check(addr)
            burst(addr)
            all_lengths(addr)
            if mode == 64:
                load_smoke(addr)
            deadline = time.monotonic() + 5
            while len(list(fds.iterdir())) > len(initial) and time.monotonic() < deadline:
                time.sleep(.01)
            assert sorted(os.readlink(p) for p in fds.iterdir()) == initial
            print(binary, mode, "passed", flush=True)

if __name__ == "__main__":
    run(BINARY, ("epoll", 1, 64, 256))
