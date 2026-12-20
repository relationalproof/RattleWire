"""Count server syscalls for a fixed exchange count, independently of timed trials."""
import argparse
import json
import os
import platform
import socket
import subprocess
import tempfile
import time
from contextlib import ExitStack
from pathlib import Path
from select import select

from benchmarks.bench import MODES
from benchmarks.metrics import binary_hashes, check_binaries
from check import expect, frame, upgrade

CONNECTIONS = 32
ROUNDS = 128


def drive(addr, connections, rounds):
    with ExitStack() as stack:
        clients = []
        for _ in range(connections):
            s = stack.enter_context(socket.create_connection(addr, timeout=5))
            upgrade(s)
            clients.append(s)
        for _ in range(rounds):
            payloads = [os.urandom(64) for s in clients]
            requests = [frame(130, data) for data in payloads]
            for s, request in zip(clients, requests):
                s.sendall(request)
            for s, data in zip(clients, payloads):
                expect(s, 130, data)
        for s in clients:
            s.sendall(frame(136, b""))
            expect(s, 136, b"")
            assert s.recv(1) == b""


def count(binary, option, *, connections=CONNECTIONS, rounds=ROUNDS):
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "strace.txt"
        # -D keeps the server as our direct child. Stop only that process.
        cmd = [os.getenv("STRACE", "strace"), "-D", "-c", "-o", str(path), binary]
        if option is not None:
            cmd.append(str(option))
        with subprocess.Popen(cmd, stdout=subprocess.PIPE, env=dict(os.environ, LC_ALL="C")) as proc:
            try:
                assert select([proc.stdout], [], [], 5)[0], "server startup timed out"
                drive(("127.0.0.1", int(proc.stdout.readline())), connections, rounds)
                assert proc.poll() is None
            finally:
                proc.terminate()
                proc.wait(timeout=5)
        for _ in range(500):
            lines = path.read_text().strip().splitlines()
            if lines and lines[-1].endswith(" total"):
                calls = {}
                for line in lines[2:]:
                    fields = line.split()
                    if len(fields) >= 5 and fields[3].isdigit():
                        calls[fields[-1]] = int(fields[3])
                assert sum(v for k, v in calls.items() if k != "total") == calls["total"]
                return calls
            time.sleep(.01)
        raise RuntimeError("incomplete strace summary")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--connections", type=int, choices=(1, CONNECTIONS), default=CONNECTIONS)
    parser.add_argument("--out", type=Path, default=Path("build/syscalls.json"))
    args = parser.parse_args()
    binaries = {path: Path(path) for path, _ in MODES.values()}
    replies = CONNECTIONS * ROUNDS
    rounds = replies // args.connections
    data = dict(kernel=platform.release(), connections=args.connections, rounds=rounds, calls={},
                sha256=binary_hashes(binaries))
    for name, command in MODES.items():
        calls = data["calls"][name] = count(*command, connections=args.connections, rounds=rounds)
        print(name, calls["total"], "calls,", round(calls["total"] / replies, 3),
              "per echo", flush=True)
    check_binaries(binaries, data["sha256"])
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(data, indent=2) + "\n")
