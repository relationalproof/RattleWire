"""Compare two RattleWire builds or two native receive capacities on Linux."""
import argparse
import json
import math
import os
import platform
import subprocess
import time
from pathlib import Path
from statistics import median

from benchmarks import isolation
from benchmarks.bench import valid_sample
from benchmarks.metrics import (add_cpu, binary_hashes, check_binaries, cpu_summary,
                                has_cpu, memory, schedstat)
from check import server

# Backend, worker count, message bytes, messages per write.
CASES = [("ws_echo", 1, size, batch) for size, batch in
         [(0, 1), (64, 1), (4096, 1), (64, 64), (126, 32), (1024, 6)]]
CASES += [("ws_echo", n, 64, batch) for n in (4, 8) for batch in (1, 64)]
CASES += [("ws_ring", 1, size, batch) for size, batch in [(0, 1), (64, 1), (64, 64)]]


PERF_EVENTS = ("cycles", "instructions")
CACHE_EVENTS = ("L1-dcache-loads", "L1-dcache-load-misses", "dTLB-load-misses", "cache-misses")


def perf_counters(output, events):
    counters = {}
    for line in output.splitlines():
        fields = line.split(",")
        if len(fields) < 3:
            continue
        name = fields[2].removesuffix(":u")
        if name not in events or fields[2] != name + ":u":
            continue
        if name in counters or len(fields) < 5 or not fields[0].isdigit():
            raise ValueError(f"invalid perf counter {name}: {line}")
        if float(fields[4]) != 100:
            raise ValueError(f"multiplexed perf counter {name}: {line}")
        counters[name] = int(fields[0])
    missing = set(events) - counters.keys()
    if missing:
        raise ValueError(f"missing perf counters: {sorted(missing)}")
    return counters


def valid_measurement(row, case, connections):
    if len(case) not in (4, 5):
        return False
    batch = case[3]
    if len(case) == 4:
        return ("batch_percent" not in row and "singles" not in row
                and valid_sample(row, batch) and row["warmup_count"] % batch == 0)
    percent = case[4]
    if (tuple(case[:2]) != ("ws_echo", 1) or type(connections) is not int or connections < 1
            or type(batch) is not int or case[2] <= 0 or batch < 2 or type(percent) is not int or not 0 <= percent <= 100
            or type(row.get("batch_percent")) is not int or row["batch_percent"] != percent
            or row.get("fragmented") or any(type(row.get(k)) is not int or row[k] < 0
                                           for k in ("singles", "batches", "count", "warmup_count"))):
        return False
    for count, key, expected in ((row["singles"], "single_p99_us", percent < 100),
                                 (row["batches"], "batch_p99_us", percent > 0)):
        p99 = row.get(key)
        if type(p99) not in (int, float) or bool(count) != expected:
            return False
        if (expected and not 0 < p99 < math.inf) or (not expected and p99 != 0):
            return False
    # Each peer can finish a partial cycle, differing by less than one full write.
    error = abs(100 * batch * row["batches"] - percent * row["count"])
    period = percent + (100 - percent) * batch
    return (error < period * connections and valid_sample(row, batch, singles=row["singles"])
            and (percent != 0 or row["p99_us"] == row["single_p99_us"])
            and (percent != 100 or row["p99_us"] == row["batch_p99_us"]))


def measure(path, load, case, args, fragmented=False, extra_args=()):
    backend, workers, size, batch = case[:4]
    cpus = ",".join(str(args.first_cpu + i) for i in range(workers))
    option = 64 if backend == "ws_ring" else workers
    with server(str(path / backend), cpus, option, extra_args=extra_args) as (addr, proc):
        cmd = ["taskset", "-c", args.clients, str(load), "-port", str(addr[1]),
               "-c", str(args.connections), "-size", str(size), "-batch", str(batch),
               "-time", f"{args.seconds}s"]
        if len(case) == 5:
            cmd.extend(["-batch-percent", str(case[4])])
        if fragmented:
            cmd.append("-fragmented")
        if args.perf:
            events = PERF_EVENTS + (CACHE_EVENTS if getattr(args, "cache", False) else ())
            cmd = ["perf", "stat", "-x,", "-e", ",".join(e + ":u" for e in events),
                   "-p", str(proc.pid), "--", *cmd]
        plan = getattr(args, "plan", None)
        if plan:
            if os.sched_getaffinity(proc.pid) != {args.first_cpu}:
                raise ValueError("worker affinity changed")
            initial = isolation.tick_snapshot(plan)
        if workers == 1:
            start = schedstat(proc.pid)
        timed = getattr(args, "timestamps", False)
        if timed:
            launch = time.monotonic_ns()
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=args.seconds + 30,
                                env=dict(os.environ, LC_ALL="C"))
        if timed:
            finish = time.monotonic_ns()
        if result.returncode:
            raise RuntimeError(result.stderr)
        row = json.loads(result.stdout)
        if timed:
            row.update(launch_ns=launch, finish_ns=finish)
        if workers == 1:
            add_cpu(row, start, schedstat(proc.pid))
        if plan:
            final = isolation.tick_snapshot(plan)
            activity = isolation.sibling_activity(isolation.totals(initial), isolation.totals(final))
            if timed:
                row["sibling_ticks"] = isolation.tick_deltas(initial, final)
            row.update(sibling_activity=activity, sibling_busy=max(activity.values(), default=0))
            if (os.sched_getaffinity(proc.pid) != {args.first_cpu} or
                    isolation.placement(args.first_cpu, args.clients, args.isolation) != plan):
                raise ValueError("CPU placement changed during comparison")
        if row.get("fragmented", False) != fragmented:
            raise ValueError("unexpected load generator fragmentation mode")
        if not valid_measurement(row, case, args.connections):
            raise ValueError("invalid client counts")
        if args.perf:
            row.update(perf_counters(result.stderr, events))
        return row


def uses_fragments(data, version):
    return data.get("fragment_both", False) or (data.get("fragment_after", False) and version == "after")


CAPACITIES = (8192, 8256)


def pair_order(trial, index):
    return ("before", "after") if (trial + index) % 2 else ("after", "before")


def validate_capacities(data):
    if "receive_capacities" not in data:
        if any("receive_capacity" in row for row in data["rows"]):
            raise ValueError("missing receive capacity settings")
        return
    sizes = data["receive_capacities"]
    hashes = data["sha256"]
    if (not isinstance(sizes, dict) or set(sizes) != {"before", "after"}
            or any(type(n) is not int or n not in CAPACITIES for n in sizes.values())
            or "isolation" not in data or data.get("fragment_after")
            or any(tuple(case[:2]) != ("ws_echo", 1) for case in data["cases"])
            or set(hashes) != {"before", "after"}
            or set(hashes["before"]) != {"ws_echo", "load"}
            or any(not isinstance(h, str) or not h for h in hashes["before"].values())
            or hashes["before"] != hashes["after"]
            or type(data["rounds"]) is not int
            or len(data["rows"]) != 2 * len(data["cases"]) * data["rounds"]):
        raise ValueError("invalid single-binary receive capacity comparison")
    expected = [(trial, case, version) for trial in range(1, data["rounds"] + 1)
                for index, case in enumerate(data["cases"]) for version in pair_order(trial, index)]
    if [(r["trial"], r["case"], r["version"]) for r in data["rows"]] != expected:
        raise ValueError("incorrect receive capacity trial order")
    for row in data["rows"]:
        if (type(row.get("receive_capacity")) is not int
                or row["receive_capacity"] != sizes[row["version"]]):
            raise ValueError("incorrect receive capacity in trial")


def summarize(data):
    validate_capacities(data)
    if "isolation" in data:
        isolation.validate_activity(data["rows"], data["isolation"]["siblings"])
    if data.get("fragment_both") and data.get("fragment_after"):
        raise ValueError("ambiguous fragmentation mode")
    if data.get("cache") and not data["perf"]:
        raise ValueError("cache counters require perf")
    cpu = has_cpu(data["rows"])
    rounds = data["rounds"]
    groups = {(tuple(case), version): {} for case in data["cases"] for version in ("before", "after")}
    if rounds < 1 or not groups or len(groups) != 2 * len(data["cases"]):
        raise ValueError("invalid comparison matrix")
    for row in data["rows"]:
        key = (tuple(row["case"]), row["version"])
        trial = row["trial"]
        if (key not in groups or type(trial) is not int or trial in groups[key]
                or not 1 <= trial <= rounds):
            raise ValueError("unknown or duplicate trial")
        if row.get("fragmented", False) != uses_fragments(data, row["version"]):
            raise ValueError("unexpected fragmentation mode")
        if not valid_measurement(row, row["case"], data.get("connections")) or row["warmup_count"] < 0:
            raise ValueError("invalid measurement")
        groups[key][trial] = row

    summaries = {}
    for key, trials in groups.items():
        if len(trials) != rounds:
            raise ValueError("incomplete comparison")
        stats = {field: median(r[field] for r in trials.values()) for field in ("rps", "p99_us")}
        if len(key[0]) == 5:
            for field in ("single_p99_us", "batch_p99_us"):
                if any(r[field] for r in trials.values()):
                    stats[field] = median(r[field] for r in trials.values())
        if cpu and key[0][1] == 1:
            stats.update(cpu_summary(trials.values()))
        if data["perf"]:
            for field in PERF_EVENTS + (CACHE_EVENTS if data.get("cache") else ()):
                if any(type(r.get(field)) is not int or r[field] < 0 for r in trials.values()):
                    raise ValueError(f"invalid perf counter {field}")
                stats[field] = median(r[field] / (r["count"] + r["warmup_count"])
                                      for r in trials.values())
        summaries[key] = stats
    for case in map(tuple, data["cases"]):
        before = groups[case, "before"]
        after = groups[case, "after"]
        result = summaries[case, "after"]
        result["ratio"] = result["rps"] / summaries[case, "before"]["rps"]
        result["wins"] = sum(after[i]["rps"] > before[i]["rps"] for i in before)
    return summaries


def paired_costs(rows):
    """Compare validated trials for one case before taking medians across time."""
    pairs = {(r["trial"], r["version"]): r for r in rows}

    def cpu(row):
        return row["cpu_ns"] / (row["count"] + row["warmup_count"])

    costs, latency = [], []
    for (trial, version), before in pairs.items():
        if version == "before":
            after = pairs[trial, "after"]
            costs.append(cpu(after) / cpu(before))
            latency.append(after["p99_us"] / before["p99_us"])
    return median(costs), sum(r < 1 for r in costs), median(latency)


def report(data):
    summaries = summarize(data)
    if "receive_capacities" in data:
        sizes = data["receive_capacities"]
        kind = "A/A control" if sizes["before"] == sizes["after"] else "A/B comparison"
        print(f"Single binary {kind}, receive bytes {sizes['before']} -> {sizes['after']}")
    if data.get("fragment_both"):
        print("Both versions use two equal fragments per message.")
    elif data.get("fragment_after"):
        print("Before uses one frame, after uses two equal fragments per message.")
    hashes = data["sha256"]
    if hashes["before"].get("load") != hashes["after"].get("load"):
        print("Different client binaries. Rates include changes in offered load.")
    for case in data["cases"]:
        print(*case)
        for version in ("before", "after"):
            stats = summaries[tuple(case), version]
            print(version, *(f"{k}={v:.2f}" for k, v in stats.items() if k not in ("wins", "ratio")))
        changed = summaries[tuple(case), "after"]
        print(f"rate {changed['ratio'] - 1:+.1%}, faster in {changed['wins']}/{data['rounds']} rounds")
        if "isolation" in data and "cpu_ns" in changed:
            rows = [r for r in data["rows"] if tuple(r["case"]) == tuple(case)]
            cpu, cheaper, latency = paired_costs(rows)
            paired = isolation.paired_stats(rows, data["rounds"])
            print(f"median paired rate {paired.center - 1:+.2%}, CPU/reply {cpu - 1:+.2%} "
                  f"(lower in {cheaper}/{data['rounds']}), p99 {latency - 1:+.2%}")
    for version, snapshots in data["memory_kib"].items():
        print(version, "RSS KiB", *(f"{stage}={snapshots[stage]['Rss']}"
                                    for stage in snapshots if stage != "connections"))
    if "isolation" in data:
        isolation.assess(data)


def main():
    parser = argparse.ArgumentParser()
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--baseline", type=Path)
    source.add_argument("--receive-capacities", nargs=2, type=int, choices=CAPACITIES,
                        metavar=("BEFORE", "AFTER"),
                        help="compare two input sizes using only the candidate ws_echo")
    parser.add_argument("--candidate", type=Path, default=Path("bazel-bin"))
    parser.add_argument("--load", type=Path, default=Path("build/load"),
                        help="checked client used for both builds")
    parser.add_argument("--baseline-load", type=Path,
                        help="override only the baseline client for a load-generator comparison")
    parser.add_argument("--first-cpu", type=int, default=0)
    parser.add_argument("--clients", default="8-15")
    parser.add_argument("--isolation", choices=("require", "observe"),
                        help="gate on isolated physical cores or only report scheduling noise")
    parser.add_argument("--connections", type=int, default=64)
    parser.add_argument("--rounds", type=int, default=4)
    parser.add_argument("--seconds", type=float, default=1.0)
    fragments = parser.add_mutually_exclusive_group()
    fragments.add_argument("--fragment-both", action="store_true",
                           help="send two equal fragments per message on both builds")
    fragments.add_argument("--fragment-after", action="store_true",
                           help="send two equal fragments per message on the candidate only")
    parser.add_argument("--timestamps", action="store_true",
                        help="record monotonic client process bounds for external sensor sampling")
    parser.add_argument("--perf", action="store_true")
    parser.add_argument("--cache", action="store_true",
                        help="include L1 data, dTLB and cache counters (implies --perf)")
    parser.add_argument("--streaming-memory", action="store_true",
                        help="sample RSS after 65,535 bytes of an unfinished message per peer")
    parser.add_argument("--case", nargs=2, type=int, action="append", metavar=("BYTES", "BATCH"),
                        help="repeatable filter for single-worker pure Rattle workloads")
    parser.add_argument("--batch-percent", type=int, nargs="+", metavar="PERCENT",
                        help="sweep logical message shares in batches for each WebSocket case")
    parser.add_argument("--out", type=Path, default=Path("build/comparison.json"))
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    args.perf = args.perf or args.cache
    if args.receive_capacities and (args.report or not args.isolation or not args.case
                                    or args.baseline_load or args.fragment_after):
        parser.error("--receive-capacities needs --case and --isolation with one client and workload")
    if args.report:
        report(json.loads(args.report.read_text()))
        return
    if min(args.rounds, args.seconds, args.connections) <= 0:
        parser.error("rounds, seconds and connections must be positive")
    cases = CASES
    if args.case:
        cases = [("ws_echo", 1, size, batch) for size, batch in args.case]
        if len(set(cases)) != len(cases) or any(not 0 <= s <= 65536 or not 1 <= b <= 256 or s * b > 1 << 20
                                                for s, b in args.case):
            parser.error("use unique cases with 0..65536 bytes, batch size 1..256 and at most 1 MiB per batch")
    if (args.fragment_after or args.fragment_both) and any(not size or size % 2 for _, _, size, _ in cases):
        parser.error("fragmentation requires explicit even WebSocket sizes")
    if args.batch_percent:
        if (not args.receive_capacities or args.fragment_both
                or any(size == 0 or batch < 2 for size, batch in args.case)
                or len(set(args.batch_percent)) != len(args.batch_percent)
                or any(not 0 <= n <= 100 for n in args.batch_percent)):
            parser.error("use unique 0..100 shares with unfragmented capacity cases and batch >= 2")
        cases = [(*case, percent) for case in cases for percent in args.batch_percent]
    baseline = args.candidate if args.receive_capacities else args.baseline or Path("build/baseline")
    versions = {"before": baseline, "after": args.candidate}
    loads = {"before": args.baseline_load or args.load, "after": args.load}
    data = dict(kernel=platform.release(), rounds=args.rounds, seconds=args.seconds,
                first_cpu=args.first_cpu, clients=args.clients, connections=args.connections,
                perf=args.perf, cache=args.cache, fragment_after=args.fragment_after, fragment_both=args.fragment_both,
                streaming_memory=args.streaming_memory, sha256={}, memory_kib={}, cases=cases, rows=[])
    if args.isolation:
        if not args.case or args.baseline_load or args.fragment_after:
            parser.error("isolation needs explicit --case and identical workloads and client")
        if args.isolation == "require" and (args.rounds < 6 or args.rounds % 2 or args.seconds < 1):
            parser.error("use an even --rounds >= 6 and --seconds >= 1 for isolation checks")
        try:
            data["isolation"] = args.plan = isolation.placement(args.first_cpu, args.clients, args.isolation)
        except ValueError as error:
            parser.error(str(error))
        print("CPU placement", args.plan, flush=True)
    options = {version: {} for version in versions}
    if args.receive_capacities:
        data["receive_capacities"] = dict(zip(versions, args.receive_capacities))
        for version, size in data["receive_capacities"].items():
            options[version] = dict(extra_args=("--receive-capacity", str(size)))
    binaries = {}
    for version, path in versions.items():
        binaries[version] = {backend: path / backend for backend, *_ in cases}
        binaries[version]["load"] = loads[version]
        data["sha256"][version] = binary_hashes(binaries[version])
        data["memory_kib"][version] = memory(
            path / "ws_echo", fragments=uses_fragments(data, version), streaming=args.streaming_memory,
            **options[version])
    for trial in range(1, args.rounds + 1):
        for index, case in enumerate(cases):
            for version in pair_order(trial, index):
                row = measure(versions[version], loads[version], case, args,
                              fragmented=uses_fragments(data, version), **options[version])
                if args.receive_capacities:
                    row["receive_capacity"] = data["receive_capacities"][version]
                row.update(case=case, trial=trial, version=version)
                data["rows"].append(row)
                print(trial, *case, version, round(row["rps"]), flush=True)
        for version in versions:
            check_binaries(binaries[version], data["sha256"][version])
        args.out.write_text(json.dumps(data, indent=2) + "\n")
    report(data)


if __name__ == "__main__":
    main()
