"""Test receive boundaries while keeping HTTP and post-FIN limits fixed."""
import argparse
import os
import subprocess

import check_conformance
from benchmarks.capacity import ROOT, SIZES
from check import check, frame, receive, server, upgrade
from check_conformance import connect
from check_handlers import check_tcp_drain


def boundary_cases(addr):
    with connect(addr) as sock:
        upgrade(sock)
        # Three extended-length binary frames span one byte either side of
        # each boundary. Add a Ping to expose dropped or misordered tails.
        for capacity in SIZES:
            for delta in (-1, 0, 1):
                size = capacity + delta
                # Each payload stays within 4096 bytes.
                data = [os.urandom(4096), os.urandom(3900), os.urandom(size - 4096 - 3900 - 24)]
                wire = b"".join(frame(130, item) for item in data)
                assert len(wire) == size
                token = size.to_bytes(2, "big")
                sock.sendall(wire + frame(137, token))
                expected = b"".join(frame(130, item, False) for item in data) + frame(138, token, False)
                assert receive(sock, len(expected)) == expected


def native_options():
    flag = "--receive-capacity"
    binary = "bazel-bin/rattlewire"
    for args in ([flag], [flag, "bad"], [flag, "-1"], [flag, "0"], [flag, "8208"],
                 [flag, "8257"], [flag, str(2**64)], [flag, "8192", flag, "8256"],
                 ["2", "invalid"], ["2", "reuseport", "extra"]):
        result = subprocess.run([binary, *args], capture_output=True, timeout=5)
        assert result.returncode > 0 and not result.stdout and b"InvalidInput" in result.stderr, args

    for path, args in ((binary, [flag, "8192"]), (binary, [flag, "8256"]),
                       (binary, ["2", "round-robin", flag, "8256"]),
                       ("bazel-bin/ws_echo", [flag, "8256", "2", "reuseport"])):
        with server(path, extra_args=args) as (addr, _):
            check_conformance.http_cases(addr)
            boundary_cases(addr)
            if args == [flag, "8256"]:
                check(addr)
        print(path, *args, "HTTP and receive boundary checks passed", flush=True)


def main():
    if not __debug__:
        raise SystemExit("requires Python assertions")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--native", action="store_true", help="check the public CLI on normal builds")
    if parser.parse_args().native:
        native_options()
        return
    binaries = []
    for capacity in SIZES:
        path = ROOT / str(capacity)
        binary = str(path / "ws_echo")
        with server(str(path / "handler_checks"), workers=1, mode="0") as (addr, proc):
            check_tcp_drain(addr, proc)
        with server(binary, workers=1) as (addr, _):
            check(addr)
            boundary_cases(addr)
        print(capacity, "TCP drain, socket and boundary checks passed", flush=True)
        binaries.append((binary, 1))
    check_conformance.run(binaries)


if __name__ == "__main__":
    main()
