"""Measure process memory at two equal occupancies of a streaming window."""
import json
import platform
from pathlib import Path

from benchmarks.metrics import binary_hashes, check_binaries, memory


def main():
    if not __debug__:
        raise SystemExit("response checking requires Python assertions")
    native, host = Path("bazel-bin/ws_echo"), Path("bazel-bin/ws_ring")
    binaries = dict(ws_echo=native, ws_ring=host)
    hashes = binary_hashes(binaries)
    runs = {backend: memory(binary, option=option, streaming=True)
            for backend, binary, option in (("native", native, 1), ("epoll", host, "epoll"),
                                            ("uring", host, 64))}
    check_binaries(binaries, hashes)
    print(json.dumps(dict(kernel=platform.release(), sha256=hashes, memory_kib=runs), indent=2))


if __name__ == "__main__":
    main()
