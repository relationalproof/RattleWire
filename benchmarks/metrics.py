"""Linux process measurements for one-worker runs."""
import hashlib
import os
import socket
from contextlib import ExitStack
from pathlib import Path
from statistics import median

from check import frame, receive, server, upgrade


def binary_hashes(paths):
    return {key: hashlib.sha256(Path(path).read_bytes()).hexdigest()
            for key, path in paths.items()}


def check_binaries(paths, expected):
    for key, digest in binary_hashes(paths).items():
        if digest != expected[key]:
            raise RuntimeError(f"{paths[key]} changed during comparison")


def schedstat(pid):
    # schedstat counts only the named task, not its other threads.
    fields = Path(f"/proc/{pid}/schedstat").read_text().split()
    return int(fields[0]), int(fields[1])


def add_cpu(row, start, end):
    row.update(cpu_ns=end[0] - start[0], runqueue_ns=end[1] - start[1])


def has_cpu(rows):
    # Older runs contain only rates and optional perf counters.
    return any("cpu_ns" in r or "runqueue_ns" in r for r in rows)


def cpu_summary(rows):
    rows = list(rows)
    for r in rows:
        if (any(type(r.get(k)) is not int for k in ("cpu_ns", "runqueue_ns", "warmup_count"))
                or r["cpu_ns"] <= 0 or r["runqueue_ns"] < 0 or r["warmup_count"] < 0):
            raise ValueError("invalid CPU sample")
    return {key: median(r[key] / (r["count"] + r["warmup_count"]) for r in rows)
            for key in ("cpu_ns", "runqueue_ns")}


def memory(binary, connections=512, option=1, fragments=False, streaming=False, extra_args=()):
    def snapshot(pid):
        lines = Path(f"/proc/{pid}/smaps_rollup").read_text().splitlines()
        return {s.split(":")[0]: int(s.split()[1]) for s in lines
                if s.startswith(("Rss:", "Private_Dirty:"))}

    with server(str(binary), workers=option, extra_args=extra_args) as (addr, proc), ExitStack() as live:
        result = dict(connections=connections, start=snapshot(proc.pid))
        clients = []
        for _ in range(connections):
            sock = live.enter_context(socket.create_connection(addr, timeout=5))
            upgrade(sock)
            clients.append(sock)
        result["upgraded"] = snapshot(proc.pid)
        for sock in clients:
            payloads = [os.urandom(64) for _ in range(64)]
            sock.sendall(b"".join(frame(130, payload) for payload in payloads))
            expected = b"".join(frame(130, payload, False) for payload in payloads)
            assert receive(sock, len(expected)) == expected
        result["after_batch"] = snapshot(proc.pid)
        if fragments or streaming:
            payload = os.urandom(4095)
            for sock in clients:
                sock.sendall(frame(2, payload) + frame(137, b"ready"))
                pong = frame(138, b"ready", False)
                assert receive(sock, len(pong)) == pong
            result["assembling"] = snapshot(proc.pid)
            if streaming:
                # Each peer now has 4095 bytes pending. Deliver another
                # 15 windows and leave exactly 4095 bytes pending again.
                payload = stream_windows(clients, payload)
                result["streaming"] = snapshot(proc.pid)
            for sock in clients:
                sock.sendall(frame(128, b"!"))
                expected = frame(128 if streaming else 130, payload + b"!", False)
                assert receive(sock, len(expected)) == expected
            result["completed"] = snapshot(proc.pid)
        return result


def stream_windows(clients, prefix):
    tail = os.urandom(15 * 4096)
    whole = prefix + tail
    expected = b"".join(frame(2 if i == 0 else 0, whole[i:i + 4096], False)
                        for i in range(0, len(tail), 4096)) + frame(138, b"ready", False)
    for sock in clients:
        sock.sendall(frame(0, tail) + frame(137, b"ready"))
        assert receive(sock, len(expected)) == expected
    return whole[len(tail):]
