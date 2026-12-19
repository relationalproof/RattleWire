"""Test receive boundaries while keeping HTTP and post-FIN limits fixed."""
import os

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


def main():
    if not __debug__:
        raise SystemExit("requires Python assertions")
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
