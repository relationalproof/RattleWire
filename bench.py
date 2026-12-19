"""Compare one worker across backends with exactly one pending request per client."""
import argparse
import json
import platform
import subprocess
from pathlib import Path
from statistics import median

from check import server

MODES = {
    "rattle": ("bazel-bin/ws_echo", None),
    "epoll": ("bazel-bin/ws_ring", "epoll"),
    "ring1": ("bazel-bin/ws_ring", 1),
    "ring64": ("bazel-bin/ws_ring", 64),
}
CASES = [(64, 1), (64, 32), (4096, 32), (0, 32)]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--cpu", type=int, default=2)
    parser.add_argument("--clients", default="3-7")
    parser.add_argument("--seconds", type=float, default=1)
    parser.add_argument("--rounds", type=int, default=4)
    parser.add_argument("--case", type=int, nargs=2, metavar=("BYTES", "CONNECTIONS"),
                        help="run only one workload (0 bytes selects HTTP)")
    parser.add_argument("--out", type=Path, default=Path("build/bench.json"))
    args = parser.parse_args()
    if args.rounds < 1 or args.seconds <= 0:
        parser.error("rounds and seconds must be positive")
    if args.case and (not 0 <= args.case[0] <= 4096 or args.case[1] < 1):
        parser.error("use 0..4096 bytes and at least one connection")
    cases = [tuple(args.case)] if args.case else CASES
    rows = []
    data = dict(kernel=platform.release(), cpu=args.cpu, clients=args.clients,
                seconds=args.seconds, rounds=args.rounds, rows=rows)
    order = list(MODES)
    for trial in range(args.rounds):
        for size, connections in cases:
            for name in order:
                path, option = MODES[name]
                with server(path, args.cpu, option) as (addr, _):
                    cmd = ["taskset", "-c", args.clients, "build/load", "-port", str(addr[1]),
                           "-size", str(size), "-c", str(connections), "-time", f"{args.seconds}s"]
                    row = json.loads(subprocess.check_output(cmd, timeout=args.seconds + 20))
                row.update(backend=name, trial=trial + 1, size=size, connections=connections)
                rows.append(row)
                print(trial + 1, name, size, connections, round(row["rps"]), row["p99_us"], flush=True)
        order = order[1:] + order[:1]
        args.out.write_text(json.dumps(data, indent=2) + "\n")
    print("Medians by size, connections, backend: replies/s, p50 and p99 in us")
    for size, connections in cases:
        for name in MODES:
            group = [r for r in rows if (r["size"], r["connections"], r["backend"]) ==
                     (size, connections, name)]
            print(size, connections, name, *(round(median(r[k] for r in group), 2)
                                            for k in ("rps", "p50_us", "p99_us")))


if __name__ == "__main__":
    main()
