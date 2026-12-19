"""Rotate three native input capacities through all six possible run orders."""
import argparse
import json
import platform
from itertools import permutations
from pathlib import Path

from benchmarks import isolation
from benchmarks.compare import measure, report
from benchmarks.metrics import binary_hashes, check_binaries

SIZES = (8192, 8208, 8256)
ORDERS = list(permutations(SIZES))
CASES = [("ws_echo", 1, size, batch) for size, batch in
         [(4096, 2), (4096, 1), (1024, 8), (64, 64), (64, 118)]]
ROOT = Path("build/capacity")


def schedule():
    for trial in range(1, len(ORDERS) + 1):
        for i, case in enumerate(CASES):
            for capacity in ORDERS[(trial - 1 + i) % len(ORDERS)]:
                yield trial, case, capacity


def compare(data):
    actual = [(r["trial"], tuple(r["case"]), r["capacity"]) for r in data["rows"]]
    if actual != list(schedule()) or data["isolation"]["mode"] != "observe":
        raise ValueError("unexpected capacity schedule or mode")
    hashes = data["sha256"]
    if len({hashes[str(n)] for n in SIZES}) != len(SIZES):
        raise ValueError("expected three distinct server binaries")
    for old, new in ((8192, 8208), (8192, 8256), (8208, 8256)):
        print(f"Input bytes {old} -> {new}")
        versions = {old: "before", new: "after"}
        pair = dict(data, cases=CASES, rounds=len(ORDERS), memory_kib={},
                    sha256={v: dict(ws_echo=hashes[str(n)], load=hashes["load"]) for n, v in versions.items()},
                    rows=[dict(r, version=versions[r["capacity"]]) for r in data["rows"]
                          if r["capacity"] in versions])
        report(pair)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--first-cpu", type=int, default=2)
    parser.add_argument("--clients", default="3-7")
    parser.add_argument("--cache", action="store_true")
    parser.add_argument("--out", type=Path, default=ROOT / "timing.json")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    if args.report:
        compare(json.loads(args.report.read_text()))
        return
    args.isolation = "observe"
    args.plan = isolation.placement(args.first_cpu, args.clients, args.isolation)
    args.connections, args.seconds, args.perf = 32, 1.0, args.cache
    paths = {str(n): ROOT / str(n) / "ws_echo" for n in SIZES}
    paths["load"] = Path("build/load")
    data = dict(kernel=platform.release(), first_cpu=args.first_cpu, clients=args.clients,
                connections=args.connections, seconds=args.seconds, perf=args.perf, cache=args.cache,
                isolation=args.plan, sha256=binary_hashes(paths), rows=[])
    for trial, case, capacity in schedule():
        row = measure(paths[str(capacity)].parent, paths["load"], case, args)
        row.update(trial=trial, case=case, capacity=capacity)
        data["rows"].append(row)
        check_binaries(paths, data["sha256"])
        args.out.write_text(json.dumps(data, indent=2) + "\n")
        print(trial, *case, capacity, round(row["rps"]), flush=True)
    compare(data)


if __name__ == "__main__":
    main()
