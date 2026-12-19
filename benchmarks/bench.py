"""Compare one worker across backends with exactly one pending request per client."""
import argparse
import json
import math
import platform
import subprocess
from pathlib import Path
from statistics import median

from benchmarks.metrics import (add_cpu, binary_hashes, check_binaries, cpu_summary,
                                has_cpu, memory, schedstat)
from check import server

MODES = {
    "rattle": ("bazel-bin/ws_echo", None),
    "epoll": ("bazel-bin/ws_ring", "epoll"),
    "ring1": ("bazel-bin/ws_ring", 1),
    "ring64": ("bazel-bin/ws_ring", 64),
}
CASES = [(64, 1), (64, 32), (4096, 32), (0, 32)]


def valid_sample(row, batch, *, singles=0):
    return (batch > 0 and row["batch"] == batch and row["count"] > 0
            and row["count"] == batch * row["batches"] + singles
            and 0 < row["elapsed"] < math.inf
            and math.isclose(row["rps"], row["count"] / row["elapsed"])
            and 0 < row["p50_us"] <= row["p95_us"] <= row["p99_us"] < math.inf)


def summarize(data):
    """Reject incomplete or inconsistent comparisons before reporting any rates."""
    groups = {}
    cpu = has_cpu(data["rows"])
    rounds = data["rounds"]
    if rounds < 1 or not data["rows"]:
        raise ValueError("empty benchmark")
    for row in data["rows"]:
        case = (row["size"], row["connections"])
        trials = groups.setdefault(case, {name: {} for name in MODES})
        name, trial = row["backend"], row["trial"]
        if (name not in trials or type(trial) is not int or trial in trials[name]
                or not 1 <= trial <= rounds):
            raise ValueError(f"invalid or duplicate trial for {case} {name} #{trial}")
        if not valid_sample(row, 1):
            raise ValueError(f"inconsistent sample for {case} {name} #{trial}")
        trials[name][trial] = row

    if "cases" in data and set(map(tuple, data["cases"])) != set(groups):
        raise ValueError("workloads differ from planned cases")
    summaries = []
    for (size, connections), trials in groups.items():
        if any(len(samples) != rounds for samples in trials.values()):
            raise ValueError(f"incomplete comparison for {size} bytes, {connections} connections")
        base = trials["rattle"]
        baseline = median(r["rps"] for r in base.values())
        for name, samples in trials.items():
            rate = median(r["rps"] for r in samples.values())
            wins = sum(r["rps"] > base[i]["rps"] for i, r in samples.items())
            costs = cpu_summary(samples.values()) if cpu else {}
            summaries.append(dict(size=size, connections=connections, backend=name,
                                  rps=rate, ratio=rate / baseline, wins=wins,
                                  **costs,
                                  **{k: median(r[k] for r in samples.values())
                                     for k in ("p50_us", "p95_us", "p99_us")}))
    return summaries


def report(data):
    rows = summarize(data)
    cpu = has_cpu(rows)
    columns = ["cpu_ns/reply", "runqueue_ns/reply"] if cpu else []
    print("bytes clients backend replies/s p50_us p95_us p99_us", *columns, "vs_rattle faster_rounds")
    for row in rows:
        comparison = ("- -" if row["backend"] == "rattle"
                      else f"{row['ratio']:.3f}x {row['wins']}/{data['rounds']}")
        print(row["size"], row["connections"], row["backend"],
              *(round(row[k], 2) for k in ("rps", "p50_us", "p95_us", "p99_us")),
              *(round(row[k], 2) for k in ("cpu_ns", "runqueue_ns") if cpu), comparison)
    for name, snapshots in data.get("memory_kib", {}).items():
        print(name, "RSS KiB", *(f"{stage}={snapshots[stage]['Rss']}"
                                 for stage in ("start", "upgraded", "after_batch")))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--load", default="build/load", help="checked client executable")
    parser.add_argument("--cpu", type=int, default=2)
    parser.add_argument("--clients", default="3-7")
    parser.add_argument("--seconds", type=float, default=1)
    parser.add_argument("--rounds", type=int, default=4)
    parser.add_argument("--case", type=int, nargs=2, metavar=("BYTES", "CONNECTIONS"),
                        help="run only one workload (0 bytes selects HTTP)")
    parser.add_argument("--out", type=Path, default=Path("build/bench.json"))
    parser.add_argument("--report", type=Path, help="check and summarize saved trials without a server")
    args = parser.parse_args()
    if args.report:
        report(json.loads(args.report.read_text()))
        return
    if args.rounds < 1 or args.seconds <= 0:
        parser.error("rounds and seconds must be positive")
    if args.case and (not 0 <= args.case[0] <= 65536 or args.case[1] < 1):
        parser.error("use 0..65536 bytes and at least one connection")
    cases = [tuple(args.case)] if args.case else CASES
    rows = []
    data = dict(kernel=platform.release(), cpu=args.cpu, clients=args.clients,
                seconds=args.seconds, rounds=args.rounds, cases=cases, rows=rows)
    binaries = {path: path for path, _ in MODES.values()}
    binaries[args.load] = args.load
    data["sha256"] = binary_hashes(binaries)
    data["memory_kib"] = {name: memory(path, option=option)
                          for name, (path, option) in MODES.items()}
    order = list(MODES)
    for trial in range(args.rounds):
        for size, connections in cases:
            for name in order:
                path, option = MODES[name]
                with server(path, args.cpu, option) as (addr, proc):
                    cmd = ["taskset", "-c", args.clients, args.load, "-port", str(addr[1]),
                           "-size", str(size), "-c", str(connections), "-time", f"{args.seconds}s"]
                    start = schedstat(proc.pid)
                    row = json.loads(subprocess.check_output(cmd, timeout=args.seconds + 20))
                    add_cpu(row, start, schedstat(proc.pid))
                row.update(backend=name, trial=trial + 1, size=size, connections=connections)
                rows.append(row)
                print(trial + 1, name, size, connections, round(row["rps"]), row["p99_us"], flush=True)
        order = order[1:] + order[:1]
        check_binaries(binaries, data["sha256"])
        args.out.write_text(json.dumps(data, indent=2) + "\n")
    report(data)


if __name__ == "__main__":
    main()
