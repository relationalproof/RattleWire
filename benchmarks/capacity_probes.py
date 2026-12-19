"""Collect untimed layout, RSS and syscall evidence for each capacity."""
import json
import os
import platform

from benchmarks.batching import CONNECTIONS, ROUNDS, trace
from benchmarks.capacity import CASES, ROOT, SIZES
from benchmarks.layout import probe
from benchmarks.metrics import binary_hashes, check_binaries, memory


def main():
    if not __debug__ or os.sysconf("SC_PAGE_SIZE") != 4096:
        raise SystemExit("requires Python assertions and 4 KiB pages")
    paths = {str(n): ROOT / str(n) / "ws_echo" for n in SIZES}
    data = dict(kernel=platform.release(), sha256=binary_hashes(paths), connections=CONNECTIONS,
                rounds=ROUNDS, builds={})
    for capacity, binary in paths.items():
        layout = probe(binary, int(capacity))
        rss = [memory(binary, streaming=True) for _ in range(3)]
        print(capacity, layout, [run["streaming"]["Rss"] for run in rss], flush=True)
        rows = []
        for _, _, size, batch in CASES:
            row = trace(binary, size, batch)
            print(size, batch, row["calls"], row["read_bytes"], row["send_bytes"], flush=True)
            rows.append(row)
        data["builds"][capacity] = dict(input_mod4096=layout, memory_kib=rss, traces=rows)
        check_binaries(paths, data["sha256"])
        (ROOT / "probes.json").write_text(json.dumps(data, indent=2) + "\n")


if __name__ == "__main__":
    main()
