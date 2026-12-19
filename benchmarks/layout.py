"""Inspect frame offsets in a local unstripped Linux x86-64 ws_echo under GDB."""
import argparse
import json
import os
import signal
import socket
import subprocess
import tempfile
import time
from collections import Counter
from contextlib import ExitStack
from pathlib import Path

from benchmarks.metrics import binary_hashes
from check import expect, frame, upgrade

# SysV x86-64 calls pass the descriptor, buffer and length in these registers.
# Collect only offsets within a page. Never time the debugged process.
SCRIPT = r"""
set confirm off
set pagination off
set disable-randomization off
set startup-with-shell off
break _read if $rdx == @CAPACITY@
commands
silent
printf "input %d %ld\n", $rdi, (long)$rsi % 4096
continue
end
break _sendto if $rdx == 4100
commands
silent
printf "reply %d %ld\n", $rdi, (long)$rsi % 4096
continue
end
run 1
"""


def offsets(output, count):
    inputs, replies = {}, {}
    for line in output.splitlines():
        if not line.startswith(("input ", "reply ")):
            continue
        kind, descriptor, offset = line.split()
        fd, pos = int(descriptor), int(offset)
        if not 0 <= pos < 4096:
            raise ValueError("invalid page offset")
        if kind == "input":
            inputs[fd] = pos
        elif fd not in inputs or fd in replies or pos != (inputs[fd] + 4) % 4096:
            raise ValueError("expected one inline reply per descriptor")
        else:
            replies[fd] = inputs[fd]
    if len(replies) != count:
        raise ValueError("incomplete offset sample")
    return dict(sorted(Counter(replies.values()).items()))


def probe(binary, capacity=8192):
    if type(capacity) is not int or capacity < 4104:
        raise ValueError("expected room for a complete 4 KiB masked frame")
    with tempfile.TemporaryDirectory() as directory, ExitStack() as clients:
        script = Path(directory, "probe.gdb")
        log = Path(directory, "output")
        script.write_text(SCRIPT.replace("@CAPACITY@", str(capacity)))
        with log.open("w") as output:
            proc = subprocess.Popen(["gdb", "-nx", "-q", "--batch", "-x", str(script), str(binary)],
                                    stdout=output, stderr=subprocess.STDOUT, start_new_session=True,
                                    env=dict(os.environ, DEBUGINFOD_URLS=""))
            try:
                deadline = time.monotonic() + 10
                while True:
                    port = next((int(s) for s in log.read_text().splitlines() if s.isdigit()), None)
                    if port:
                        break
                    if proc.poll() is not None or time.monotonic() >= deadline:
                        raise RuntimeError(log.read_text())
                    time.sleep(.02)
                for _ in range(32):
                    sock = clients.enter_context(socket.create_connection(("127.0.0.1", port), timeout=5))
                    upgrade(sock)
                    sock.sendall(frame(130, b"x" * 4096))
                    expect(sock, 130, b"x" * 4096)
            finally:
                if proc.poll() is None:
                    proc.send_signal(signal.SIGINT)
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        os.killpg(proc.pid, signal.SIGKILL)
                        proc.wait()
        return offsets(log.read_text(), 32)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("--capacity", type=int, default=8192)
    args = parser.parse_args()
    if not __debug__ or os.sysconf("SC_PAGE_SIZE") != 4096:
        parser.error("requires Python assertions and 4 KiB pages")
    print(json.dumps(dict(sha256=binary_hashes({"ws_echo": args.binary})["ws_echo"],
                          input_mod4096=probe(args.binary, args.capacity))))
