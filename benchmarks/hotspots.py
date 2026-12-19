"""Sample user cycles for one native worker, keeping symbol offsets only."""
import argparse
import json
import os
import platform
import re
import subprocess
import tempfile
from collections import Counter
from pathlib import Path

from benchmarks.bench import valid_sample
from benchmarks.isolation import placement
from benchmarks.metrics import binary_hashes, check_binaries
from check import server

CASES = [(64, 1), (64, 64), (4096, 1), (4096, 2)]
PERIOD = 100003


def histogram(lines):
    counts = Counter()
    for line in lines:
        # perf needs ip to emit sym. Drop absolute addresses, including
        # samples that skidded outside the executable at syscall boundaries.
        match = re.fullmatch(r"\s*[0-9a-f]+\s+(.+)", line)
        if not match:
            raise ValueError("unexpected perf sample or lost record")
        symbol = match.group(1)
        if not re.fullmatch(r"[A-Za-z_][\w:#.<>-]*(?:\+0x[0-9a-f]+)?", symbol):
            symbol = "[unknown]"
        counts[symbol] += 1
    if not any(s.startswith("wire_runtime::serve") for s in counts):
        raise ValueError("no native event loop samples, check symbols and perf permissions")
    return counts


def sample(args, size, batch):
    with tempfile.TemporaryDirectory() as tmp:
        trace = str(Path(tmp) / "perf.data")
        env = dict(os.environ, LC_ALL="C")
        with server(str(args.binary), args.cpu, 1) as (addr, proc):
            cmd = ["perf", "record", "-m", "32", "-e", "cycles:u", "-c", str(PERIOD),
                   "-p", str(proc.pid), "-o", trace, "--", "taskset", "-c", args.clients,
                   str(args.load), "-port", str(addr[1]), "-c", "32", "-size", str(size),
                   "-batch", str(batch), "-time", "3s"]
            run = subprocess.run(cmd, stdout=subprocess.PIPE, text=True, check=True, env=env, timeout=40)
            client = json.loads(run.stdout)
            if not valid_sample(client, batch) or client["fragmented"]:
                raise ValueError("invalid load sample")
        script = subprocess.check_output(["perf", "script", "-i", trace, "--show-lost-events",
                                          "-F", "ip,sym,symoff"], env=env, text=True)
        counts = histogram(script.splitlines())
        return dict(size=size, batch=batch, verified=client["count"] + client["warmup_count"],
                    samples=sum(counts.values()), offsets=dict(counts.most_common()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=Path("bazel-bin/ws_echo"))
    parser.add_argument("--load", type=Path, default=Path("build/load"))
    parser.add_argument("--cpu", type=int, default=2)
    parser.add_argument("--clients", default="3-7")
    parser.add_argument("--out", type=Path, default=Path("build/hotspots.json"))
    args = parser.parse_args()
    binaries = dict(ws_echo=args.binary, load=args.load)
    data = dict(kernel=platform.release(), perf=subprocess.check_output(["perf", "version"], text=True).strip(),
                sha256=binary_hashes(binaries), placement=placement(args.cpu, args.clients, "observe"),
                period=PERIOD, event="cycles:u", connections=32, seconds=3, rows=[])
    for size, batch in CASES:
        row = sample(args, size, batch)
        data["rows"].append(row)
        print(size, batch, row["samples"], "samples", row["offsets"].get("[unknown]", 0), "unknown")
    check_binaries(binaries, data["sha256"])
    args.out.write_text(json.dumps(data, indent=2) + "\n")


if __name__ == "__main__":
    main()
