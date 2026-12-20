"""Scale client cores, then compare single-worker epoll and io_uring under the same load."""
import argparse
import json
import os
import platform
import subprocess
from pathlib import Path
from statistics import median

from benchmarks import isolation
from benchmarks.bench import MODES, valid_sample
from benchmarks.metrics import binary_hashes, check_binaries, cpu_summary
from check import server

SIZES = (0, 64, 1024, 4096)
STAGES = {"scale": 4, "backends": 8}
CONNECTIONS = 32
SECONDS = 2
WARMUP = .350
LOAD = "build/load"


def schedule(stage):
    # Each option occupies every position once per block of four rounds.
    # Each ordered pair also occurs once as immediate neighbors.
    options = [("rattle", n) for n in range(1, 5)] if stage == "scale" else [(k, 4) for k in MODES]
    for i in range(STAGES[stage]):
        for j in range(4):
            size = SIZES[(i + j) % 4]
            for offset in (0, 1, 3, 2):
                yield i + 1, size, *options[(i + offset) % 4]


def measure(plan, trial, size, backend, width):
    worker, *clients = plan["selected"]
    mask = ",".join(map(str, clients[:width]))
    binary, option = MODES[backend]
    with server(binary, worker, option) as (addr, proc):
        if os.sched_getaffinity(proc.pid) != {worker}:
            raise ValueError("worker placement changed")
        start = isolation.snapshot(plan)
        cmd = ["taskset", "-c", mask, LOAD, "-worker-pid", str(proc.pid), "-port", str(addr[1]),
               "-size", str(size), "-c", str(CONNECTIONS), "-batch", "1", "-time", f"{SECONDS}s"]
        output = subprocess.check_output(cmd, timeout=SECONDS + 30, env=dict(os.environ, GOMAXPROCS=str(width)))
        activity = isolation.sibling_activity(start, isolation.snapshot(plan))
        if os.sched_getaffinity(proc.pid) != {worker}:
            raise ValueError("worker placement changed")
    row = json.loads(output)
    row.update(trial=trial, size=size, backend=backend, width=width,
               sibling_activity=activity, sibling_busy=max(activity.values(), default=0))
    return row


def validate_row(row):
    if (row["fragmented"] or not valid_sample(row, 1) or row["elapsed"] < SECONDS
            or row["gomaxprocs"] != row["width"]
            or any(type(row[k]) is not int or row[k] <= 0 for k in
                   ("cpu_ns", "client_cpu_ns", "count", "warmup_count"))
            or type(row["runqueue_ns"]) is not int or row["runqueue_ns"] < 0):
        raise ValueError("invalid single-message load or CPU counters")
    # Allow for scheduler clock granularity and the two barrier snapshots.
    ns = (row["elapsed"] + WARMUP) * 1e9
    if row["cpu_ns"] + row["runqueue_ns"] > ns * 1.01 or row["client_cpu_ns"] > ns * row["width"] * 1.01:
        raise ValueError("CPU usage exceeds available time")


def collect(stage, worker, clients, mode, out):
    plan = isolation.placement(worker, clients, mode)
    if len(plan["selected"]) != 5:
        raise ValueError("select exactly four client CPUs on separate physical cores")
    binaries = {path: Path(path) for path, _ in MODES.values()}
    binaries[LOAD] = Path(LOAD)
    data = dict(stage=stage, connections=CONNECTIONS, seconds=SECONDS, placement=plan,
                kernel=platform.release(), sha256=binary_hashes(binaries), rows=[])
    for case in schedule(stage):
        row = measure(plan, *case)
        validate_row(row)
        data["rows"].append(row)
        if plan != isolation.placement(worker, clients, mode):
            raise ValueError("CPU placement changed")
        print(*case, round(row["rps"]), f'{busy(row):.1%}', flush=True)
        check_binaries(binaries, data["sha256"])
        out.write_text(json.dumps(data, indent=2) + "\n")
    return data


def busy(row):
    return row["cpu_ns"] / ((row["elapsed"] + WARMUP) * 1e9)


def groups(data):
    stage, rows, plan = data["stage"], data["rows"], data["placement"]
    if (stage not in STAGES or data["connections"] != CONNECTIONS or data["seconds"] != SECONDS
            or len(plan["selected"]) != 5 or plan["mode"] not in ("require", "observe")
            or (plan["mode"] == "require" and plan["unisolated"])
            or len(set(plan["selected"] + plan["siblings"])) != 5 + len(plan["siblings"])
            or [(r["trial"], r["size"], r["backend"], r["width"]) for r in rows] != list(schedule(stage))):
        raise ValueError("wrong placement, workload or trial order")
    isolation.validate_activity(rows, plan["siblings"])
    result = {}
    for row in rows:
        validate_row(row)
        result.setdefault((row["size"], row["backend"], row["width"]), []).append(row)
    return result


def report(data):
    matrix = groups(data)
    print("bytes backend clients replies/s p99_us ns/reply worker_busy client_cores peak_wait peak_sibling")
    for key, rows in sorted(matrix.items()):
        summary = cpu_summary(rows)
        print(*key, round(median(r["rps"] for r in rows)), round(median(r["p99_us"] for r in rows), 1),
              round(summary["cpu_ns"]), f'{median(map(busy, rows)):.1%}',
              f'{median(r["client_cpu_ns"] / ((r["elapsed"] + WARMUP) * 1e9) for r in rows):.2f}',
              f'{max(map(isolation.wait_share, rows)):.2%}', f'{max(r["sibling_busy"] for r in rows):.2%}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--stage", choices=STAGES)
    source.add_argument("--report", type=Path)
    parser.add_argument("--worker", type=int, default=2)
    parser.add_argument("--clients", default="3-6")
    parser.add_argument("--isolation", choices=("observe", "require"), default="require")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.report:
        data = json.loads(args.report.read_text())
    else:
        data = collect(args.stage, args.worker, args.clients, args.isolation,
                       args.out or Path(f"build/{args.stage}.json"))
    report(data)


if __name__ == "__main__":
    main()
