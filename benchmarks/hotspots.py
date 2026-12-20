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

from benchmarks.compare import PERF_EVENTS, perf_counters, valid_measurement
from benchmarks.isolation import placement
from benchmarks.metrics import add_cpu, binary_hashes, check_binaries, schedstat
from check import server

CASES = [(64, 1), (64, 64), (4096, 1), (4096, 2)]
LOW_BATCH = [(64, 1, None)] + [(size, batch, percent) for size, batch in ((1024, 8), (4096, 2))
                               for percent in (0, 10, 25)]
PERIOD = 100003
CONNECTIONS = 32
WARMUP_SECONDS = .350  # load.go starts the steady-state clock after 350 ms.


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


def cpu_ticks(stat):
    # comm may contain spaces and parentheses. Fields 14 and 15 follow state (3).
    user, system = stat.rsplit(")", 1)[1].split()[11:13]
    return int(user), int(system)


def run_pass(args, case, mode, trace=None):
    _, _, size, batch = case[:4]
    with server(str(args.binary), args.cpu, 1) as (addr, proc):
        cmd = ["taskset", "-c", args.clients, str(args.load), "-port", str(addr[1]),
               "-c", str(CONNECTIONS), "-size", str(size), "-batch", str(batch),
               "-time", f"{args.seconds}s"]
        if len(case) == 5:
            cmd.extend(["-batch-percent", str(case[4])])
        if mode == "record":
            cmd = ["perf", "record", "-m", "32", "-e", "cycles:u", "-c", str(PERIOD),
                   "-p", str(proc.pid), "-o", trace, "--", *cmd]
        elif mode == "stat":
            cmd = ["perf", "stat", "-x,", "-e", ",".join(e + ":u" for e in PERF_EVENTS),
                   "-p", str(proc.pid), "--", *cmd]
        elif mode == "time":
            path = Path(f"/proc/{proc.pid}/stat")
            user, system = cpu_ticks(path.read_text())
            start = schedstat(proc.pid)
        else:
            raise ValueError("unknown profile mode")
        run = subprocess.run(cmd, capture_output=True, text=True, env=dict(os.environ, LC_ALL="C"),
                             timeout=args.seconds + 30)
        if run.returncode:
            raise RuntimeError(run.stderr)
        row = json.loads(run.stdout)
        if mode == "time":
            add_cpu(row, start, schedstat(proc.pid))
            end_user, end_system = cpu_ticks(path.read_text())
            row.update(user_ticks=end_user - user, system_ticks=end_system - system)
        elif mode == "stat":
            row.update(perf_counters(run.stderr, PERF_EVENTS))
        if row["fragmented"] or not valid_measurement(row, case, CONNECTIONS):
            raise ValueError("invalid load sample")
        return row


def workload(size, batch, percent):
    base = ("ws_echo", 1, size, batch)
    return base if percent is None else (*base, percent)


def sample(args, size, batch, percent=None):
    case = workload(size, batch, percent)
    with tempfile.TemporaryDirectory() as tmp:
        trace = str(Path(tmp) / "perf.data")
        client = run_pass(args, case, "record", trace)
        script = subprocess.check_output(["perf", "script", "-i", trace, "--show-lost-events",
                                          "-F", "ip,sym,symoff"], env=dict(os.environ, LC_ALL="C"), text=True)
        counts = histogram(script.splitlines())
    row = dict(size=size, batch=batch, verified=client["count"] + client["warmup_count"],
               samples=sum(counts.values()), offsets=dict(counts.most_common()))
    if args.low_batch:
        # Keep independent denominators. Sampling interrupts perturb CPU time.
        row.update(percent=percent, record=client, stat=run_pass(args, case, "stat"),
                   time=run_pass(args, case, "time"))
    return row


def summarize(data):
    """Replay the three passes per workload, including warmup in CPU costs."""
    hz = data["ticks_per_second"]
    if (type(data["seconds"]) is not int or data["seconds"] <= 0
            or type(hz) is not int or hz <= 0 or data["connections"] != CONNECTIONS
            or data["event"] != "cycles:u" or data["period"] != PERIOD
            or [(r["size"], r["batch"], r["percent"]) for r in data["rows"]] != LOW_BATCH):
        raise ValueError("unexpected low-batch profile")
    results = []
    for row in data["rows"]:
        size, batch, percent = row["size"], row["batch"], row["percent"]
        case = workload(size, batch, percent)
        counts = {}
        for mode in ("record", "stat", "time"):
            trial = row[mode]
            if (trial["fragmented"] or not valid_measurement(trial, case, CONNECTIONS)
                    or trial["elapsed"] < data["seconds"]
                    or type(trial["warmup_count"]) is not int or trial["warmup_count"] < 0):
                raise ValueError("invalid profile workload")
            counts[mode] = trial["count"] + trial["warmup_count"]
        offsets = row["offsets"]
        if (counts["record"] != row["verified"] or sum(offsets.values()) != row["samples"]
                or any(type(n) is not int or n < 1 for n in offsets.values())
                or not any(s.startswith("wire_runtime::serve#") for s in offsets)):
            raise ValueError("inconsistent cycle samples")
        timed, stat = row["time"], row["stat"]
        user, system = timed["user_ticks"], timed["system_ticks"]
        if (any(type(n) is not int or n < 0 for n in (user, system, timed["runqueue_ns"]))
                or user + system == 0 or type(timed["cpu_ns"]) is not int or timed["cpu_ns"] <= 0
                or any(type(stat[k]) is not int or stat[k] <= 0 for k in PERF_EVENTS)):
            raise ValueError("invalid worker CPU accounting")
        results.append(dict(size=size, batch=batch, percent=percent,
                            system_share=system / (user + system),
                            # CPU accounting includes setup and teardown as well.
                            busy_upper=timed["cpu_ns"] / (1e9 * (timed["elapsed"] + WARMUP_SECONDS)),
                            cpu_ns=timed["cpu_ns"] / counts["time"],
                            wait_ns=timed["runqueue_ns"] / counts["time"],
                            tick_cpu_ns=(user + system) * 1e9 / hz / counts["time"],
                            unknown_share=offsets.get("[unknown]", 0) / row["samples"],
                            **{k: stat[k] / counts["stat"] for k in PERF_EVENTS}))
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, default=Path("bazel-bin/ws_echo"))
    parser.add_argument("--load", type=Path, default=Path("build/load"))
    parser.add_argument("--cpu", type=int, default=2)
    parser.add_argument("--clients", default="3-7")
    parser.add_argument("--out", type=Path, default=Path("build/hotspots.json"))
    parser.add_argument("--seconds", type=int, default=3)
    parser.add_argument("--low-batch", action="store_true",
                        help="profile single and sparse batched messages with separate CPU and counter passes")
    parser.add_argument("--isolation", choices=("observe", "require"), default="observe")
    parser.add_argument("--report", type=Path, help="replay a low-batch profile without perf")
    args = parser.parse_args()
    if args.report:
        print(json.dumps(summarize(json.loads(args.report.read_text())), indent=2))
        return
    if args.seconds < 1:
        parser.error("seconds must be positive")
    binaries = dict(ws_echo=args.binary, load=args.load)
    data = dict(kernel=platform.release(), perf=subprocess.check_output(["perf", "version"], text=True).strip(),
                sha256=binary_hashes(binaries), placement=placement(args.cpu, args.clients, args.isolation),
                period=PERIOD, event="cycles:u", connections=CONNECTIONS, seconds=args.seconds, rows=[])
    if args.low_batch:
        data["ticks_per_second"] = os.sysconf("SC_CLK_TCK")
    for case in LOW_BATCH if args.low_batch else CASES:
        row = sample(args, *case)
        data["rows"].append(row)
        print(*case, row["samples"], "samples", row["offsets"].get("[unknown]", 0), "unknown", flush=True)
        if placement(args.cpu, args.clients, args.isolation) != data["placement"]:
            raise ValueError("CPU placement changed")
    check_binaries(binaries, data["sha256"])
    if args.low_batch:
        summarize(data)
    args.out.write_text(json.dumps(data, indent=2) + "\n")


if __name__ == "__main__":
    main()
