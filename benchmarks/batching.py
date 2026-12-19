"""Count native socket and epoll calls during checked WebSocket data exchanges."""
import argparse
import json
import os
import platform
import re
import socket
import subprocess
import tempfile
import time
from collections import Counter
from contextlib import ExitStack
from pathlib import Path
from select import select

from benchmarks.metrics import binary_hashes, check_binaries
from check import frame, receive, upgrade

CASES = [(64, 1), (64, 8), (64, 64), (64, 117), (64, 118), (64, 128), (4096, 1), (4096, 2)]
CONNECTIONS = 32
ROUNDS = 16
CALLS = ("read", "sendto", "epoll_wait", "epoll_ctl", "accept4")


def analyze(lines, connections, rounds, size, batch):
    # Sequential upgrades each end with one 129-byte reply from ws_echo.
    # Peers remain open until the server stops, so no teardown enters the window.
    replies = connections * rounds * batch
    payload = bytes(size)
    expected_in = replies * len(frame(130, payload))
    expected_out = replies * len(frame(130, payload, False))
    upgraded = set()
    calls, errors, reads, sends, events = (Counter() for _ in range(5))
    incoming = outgoing = 0
    for line in lines:
        match = re.fullmatch(r"(\w+)\((\d+),.*\)\s+= (-?\d+)(?: (.*))?", line)
        if not match:
            raise ValueError(f"unexpected trace line {line!r}")
        name, fd, result, error = match.groups()
        n = int(result)
        if len(upgraded) < connections:
            if name == "sendto":
                if n != 129 or fd in upgraded:
                    raise ValueError("unexpected upgrade response")
                upgraded.add(fd)
            continue
        if name not in CALLS or name == "accept4" or (name in ("read", "sendto") and fd not in upgraded):
            raise ValueError("unexpected socket or call")
        calls[name] += 1
        if n < 0:
            if not error or error.split()[0] not in ("EAGAIN", "EINTR"):
                raise ValueError("unexpected syscall error")
            errors[f"{name} {error.split()[0]}"] += 1
        elif name == "epoll_wait":
            events[n] += 1
        elif name == "read":
            reads[n] += 1
            incoming += n
        elif name == "sendto":
            sends[n] += 1
            outgoing += n
            if outgoing == expected_out:
                break
    if incoming != expected_in or outgoing != expected_out or not events:
        raise ValueError("incomplete or inconsistent data trace")
    return dict(size=size, batch=batch, replies=replies, calls=calls, errors=errors,
                read_bytes=reads, send_bytes=sends, ready_events=events)


def exchange(addr, stack, size, batch):
    clients = []
    for _ in range(CONNECTIONS):
        sock = stack.enter_context(socket.create_connection(addr, timeout=10))
        upgrade(sock)
        clients.append(sock)
    for _ in range(ROUNDS):
        requests, responses = [], []
        for _ in clients:
            data = [os.urandom(size) for _ in range(batch)]
            requests.append(b"".join(frame(130, item) for item in data))
            responses.append(b"".join(frame(130, item, False) for item in data))
        for sock, request in zip(clients, requests):
            sock.sendall(request)
        for sock, want in zip(clients, responses):
            if receive(sock, len(want)) != want:
                raise ValueError("wrong batch response")


def trace(binary, size, batch):
    with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
        log = Path(tmp) / "calls"
        cmd = [os.getenv("STRACE", "strace"), "-D", "-s", "0", "-o", str(log),
               "-e", "trace=" + ",".join(CALLS), str(binary), "1"]
        with subprocess.Popen(cmd, stdout=subprocess.PIPE, env=dict(os.environ, LC_ALL="C")) as proc:
            try:
                if not select([proc.stdout], [], [], 10)[0]:
                    raise TimeoutError("server startup")
                exchange(("127.0.0.1", int(proc.stdout.readline())), stack, size, batch)
            finally:
                proc.terminate()
                proc.wait(timeout=5)
        # The detached tracer may still be flushing after its tracee exits.
        for _ in range(500):
            lines = log.read_text().splitlines()
            if lines and lines[-1].startswith("+++ killed by SIGTERM"):
                return analyze(lines, CONNECTIONS, ROUNDS, size, batch)
            time.sleep(.01)
        raise TimeoutError("incomplete trace")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=Path("bazel-bin/ws_echo"))
    parser.add_argument("--out", type=Path, default=Path("build/batching.json"))
    args = parser.parse_args()
    binaries = {"ws_echo": args.binary}
    data = dict(kernel=platform.release(), connections=CONNECTIONS, rounds=ROUNDS,
                sha256=binary_hashes(binaries), rows=[])
    for size, batch in CASES:
        row = trace(args.binary, size, batch)
        data["rows"].append(row)
        print(size, batch, row["calls"], row["errors"], flush=True)
    check_binaries(binaries, data["sha256"])
    args.out.write_text(json.dumps(data, indent=2) + "\n")


if __name__ == "__main__":
    main()
