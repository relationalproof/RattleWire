"""Linux topology and descriptor lifetime checks for the two listener modes."""
import os
import socket
import sys
import time
from contextlib import ExitStack
from pathlib import Path

from check import check, server, upgrade


def registrations(pid):
    per_worker = []
    for entry in Path(f"/proc/{pid}/fdinfo").iterdir():
        text = entry.read_text()
        n = sum(line.startswith("tfd:") for line in text.splitlines())
        if n or os.readlink(f"/proc/{pid}/fd/{entry.name}") == "anon_inode:[eventpoll]":
            per_worker.append(n)
    return sorted(per_worker)


def topology(binary, workers, mode):
    with server(binary, workers=workers, mode=mode) as (addr, proc):
        initial = registrations(proc.pid)
        expected = [1] * workers if mode == "reuseport" else [0] * (workers - 1) + [1]
        assert initial == expected, (initial, expected)
        descriptors = Path(f"/proc/{proc.pid}/fd")
        count = len(list(descriptors.iterdir()))
        with ExitStack() as live:
            for _ in range(256):
                sock = live.enter_context(socket.create_connection(addr, timeout=3))
                upgrade(sock)
            active = registrations(proc.pid)
            assert len(active) == workers and sum(active) == 256 + sum(initial)
            socket_count = 0
            for fd in descriptors.iterdir():
                if int(fd.name) < 3 or not os.readlink(fd).startswith("socket:"):
                    continue
                text = (descriptors.parent / "fdinfo" / fd.name).read_text()
                flags = int(text.split("flags:")[1].split()[0], 8)
                assert flags & os.O_NONBLOCK and flags & os.O_CLOEXEC, oct(flags)
                socket_count += 1
            assert socket_count == sum(active)
            if mode == "round-robin":
                assert active == [n + 256 // workers for n in initial]
        check(addr)
        deadline = time.monotonic() + 3
        while len(list(descriptors.iterdir())) != count and time.monotonic() < deadline:
            time.sleep(.01)
        assert len(list(descriptors.iterdir())) == count
        assert registrations(proc.pid) == initial
        print(binary, workers, mode, "registrations including listeners", active, "passed")


if __name__ == "__main__":
    for path in sys.argv[1:]:
        for n in (1, 4, 16):
            for strategy in ("round-robin", "reuseport"):
                topology(path, n, strategy)
