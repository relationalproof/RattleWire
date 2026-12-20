"""Scale client cores, then compare single-worker epoll and io_uring under the same load."""
import argparse
import json
import os
import platform
import subprocess
import sys
import time
from array import array
from pathlib import Path
from select import select
from statistics import median

from benchmarks import isolation
from benchmarks.bench import MODES, valid_sample
from benchmarks.compare import paired_costs
from benchmarks.metrics import add_cpu, binary_hashes, check_binaries, cpu_summary, memory, schedstat
from check import server

SIZES = (0, 64, 1024, 4096)
LIMITS = (1, 2, 4, 8, 16, 32, 64, 128)
CURVES = {"limits": SIZES, "limits128": (64,)}
STAGES = {"scale": 4, "backends": 8, "completion": 6, **{name: len(LIMITS) for name in CURVES}}
SERVERS = {**MODES, **{f"ring{n}": (MODES["ring64"][0], n) for n in LIMITS},
           "completion": ("bazel-bin/experimental/completion/ws_completion", 64)}
CONNECTIONS = 32
SECONDS = 2
WARMUP = .350
LOAD = "build/load"


def connections(stage):
    return 128 if stage == "limits128" else CONNECTIONS


def schedule(stage):
    # Balance each option's position and immediate neighbors.
    if stage == "completion":
        options = [("ring64", 4), ("completion", 4)]
        order = (0, 1)
    elif stage in CURVES:
        options = [(f"ring{n}", 4) for n in LIMITS]
        order = (0, 1, 7, 2, 6, 3, 5, 4)
    else:
        options = [("rattle", n) for n in range(1, 5)] if stage == "scale" else [(k, 4) for k in MODES]
        order = (0, 1, 3, 2)
    sizes = CURVES.get(stage, SIZES)
    for i in range(STAGES[stage]):
        for j in range(len(sizes)):
            size = sizes[(i + j) % len(sizes)]
            for offset in order:
                yield i + 1, size, *options[(i + offset) % len(options)]


def wait_for(clients, marker):
    deadline = time.monotonic() + SECONDS + 15
    for proc in clients:
        if not select([proc.stdout], [], [], max(0, deadline - time.monotonic()))[0]:
            raise TimeoutError("client missed load barrier")
        if proc.stdout.read(1) != marker:
            raise RuntimeError("client exited before load barrier")


def release(clients, marker):
    for proc in clients:
        proc.stdin.write(marker)
        proc.stdin.flush()


def merge(outputs, duration):
    samples, shards = [], []
    for output in outputs:
        header, raw = output.split(b"\n", 1)
        shard = json.loads(header)
        validate_row(dict(shard, width=1))
        if len(raw) != shard["count"] * 8:
            raise ValueError("wrong number of latency samples")
        values = array("q", raw)
        if sys.byteorder != "little":
            values.byteswap()
        if values[0] <= 0 or any(values[(len(values) * q - 1) // 100] / 1000 != shard[f"p{q}_us"]
                                 for q in (50, 95, 99)):
            raise ValueError("inconsistent shard latency samples")
        samples.extend(values)
        shards.append({k: shard[k] for k in ("count", "warmup_count", "client_cpu_ns", "elapsed")})
    samples.sort()
    n = len(samples)
    # The coordinator's interval covers every client's timed requests.
    elapsed = duration / 1e9 - WARMUP
    return dict(batch=1, fragmented=False, batches=n, count=n, elapsed=elapsed, rps=n / elapsed,
                warmup_count=sum(s["warmup_count"] for s in shards),
                client_cpu_ns=sum(s["client_cpu_ns"] for s in shards), shards=shards,
                **{f"p{q}_us": samples[(n * q - 1) // 100] / 1000 for q in (50, 95, 99)})


def pinned(clients, pid, port, size, worker, peers=CONNECTIONS):
    processes = []
    try:
        for i, cpu in enumerate(clients):
            count = len(range(i, peers, len(clients)))
            cmd = ["taskset", "-c", str(cpu), LOAD, "-worker-pid", str(pid), "-shard",
                   "-port", str(port), "-size", str(size), "-c", str(count), "-time", f"{SECONDS}s"]
            processes.append(subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                              env=dict(os.environ, GOMAXPROCS="1")))
        wait_for(processes, b"R")
        for cpu, proc in zip(clients, processes):
            if os.sched_getaffinity(proc.pid) != {cpu}:
                raise ValueError("wrong client affinity")
        worker_plan = {"siblings": [worker]}
        before = isolation.tick_snapshot(worker_plan)
        start = schedstat(pid)
        launch = time.monotonic_ns()
        release(processes, b"R")
        wait_for(processes, b"D")
        duration = time.monotonic_ns() - launch
        end = schedstat(pid)
        after = isolation.tick_snapshot(worker_plan)
        release(processes, b"D")
        outputs = [proc.communicate(timeout=15)[0] for proc in processes]
        if any(p.returncode for p in processes):
            raise RuntimeError("load failed")
        row = merge(outputs, duration)
        add_cpu(row, start, end)
        row["worker_ticks"] = isolation.tick_deltas(before, after)[str(worker)]
        return row
    finally:
        for proc in processes:
            if proc.poll() is None:
                proc.kill()
            proc.wait()
            proc.stdin.close()
            proc.stdout.close()


def measure(plan, trial, size, backend, width, *, shared=False, peers=CONNECTIONS):
    worker, *clients = plan["selected"]
    mask = ",".join(map(str, clients[:width]))
    binary, option = SERVERS[backend]
    with server(binary, worker, option) as (addr, proc):
        if os.sched_getaffinity(proc.pid) != {worker}:
            raise ValueError("worker placement changed")
        start = isolation.snapshot(plan)
        if shared:
            cmd = ["taskset", "-c", mask, LOAD, "-worker-pid", str(proc.pid), "-port", str(addr[1]),
                   "-size", str(size), "-c", str(peers), "-batch", "1", "-time", f"{SECONDS}s"]
            output = subprocess.check_output(cmd, timeout=SECONDS + 30, env=dict(os.environ, GOMAXPROCS=str(width)))
            row = json.loads(output)
        else:
            row = pinned(clients[:width], proc.pid, addr[1], size, worker, peers)
        activity = isolation.sibling_activity(start, isolation.snapshot(plan))
        if os.sched_getaffinity(proc.pid) != {worker}:
            raise ValueError("worker placement changed")
    row.update(trial=trial, size=size, backend=backend, width=width,
               sibling_activity=activity, sibling_busy=max(activity.values(), default=0))
    return row


def validate_row(row):
    if (row["fragmented"] or not valid_sample(row, 1) or row["elapsed"] < SECONDS
            or type(row["width"]) is not int or not 1 <= row["width"] <= 4
            or ("shards" not in row and row.get("gomaxprocs") != row["width"])
            or any(type(row[k]) is not int or row[k] <= 0 for k in
                   ("cpu_ns", "client_cpu_ns", "count", "warmup_count"))
            or type(row["runqueue_ns"]) is not int or row["runqueue_ns"] < 0):
        raise ValueError("invalid single-message load or CPU counters")
    if "shards" in row:
        shards, ticks = row["shards"], row["worker_ticks"]
        if (len(shards) != row["width"] or "gomaxprocs" in row
                or any(not SECONDS <= s["elapsed"] <= row["elapsed"]
                       or s["client_cpu_ns"] > (s["elapsed"] + WARMUP) * 1.01e9 for s in shards)
                or any(any(type(s[k]) is not int or s[k] <= 0 for s in shards)
                       or sum(s[k] for s in shards) != row[k]
                       for k in ("count", "warmup_count", "client_cpu_ns"))):
            raise ValueError("inconsistent client shards")
        if (set(ticks) != {*isolation.BUSY_FIELDS, "rest"}
                or any(type(n) is not int or n < 0 for n in ticks.values()) or not sum(ticks.values())):
            raise ValueError("invalid worker CPU ticks")
    # Allow for scheduler clock granularity and the two barrier snapshots.
    ns = (row["elapsed"] + WARMUP) * 1e9
    if row["cpu_ns"] + row["runqueue_ns"] > ns * 1.01 or row["client_cpu_ns"] > ns * row["width"] * 1.01:
        raise ValueError("CPU usage exceeds available time")


def collect(stage, worker, clients, mode, out, shared=False):
    plan = isolation.placement(worker, clients, mode)
    if len(plan["selected"]) != 5:
        raise ValueError("select exactly four client CPUs on separate physical cores")
    binaries = {path: Path(path) for path, _ in MODES.values()}
    if stage == "completion":
        binaries = {SERVERS[name][0]: Path(SERVERS[name][0]) for name in ("ring64", "completion")}
    binaries[LOAD] = Path(LOAD)
    data = dict(stage=stage, driver="shared" if shared else "pinned", connections=connections(stage),
                seconds=SECONDS, placement=plan, kernel=platform.release(), sha256=binary_hashes(binaries), rows=[])
    if stage == "completion":
        # Probe resident pages separately, before starting the timed pairs.
        data["memory_kib"] = {name: memory(SERVERS[name][0], option=64, fragments=True)
                              for name in ("ring64", "completion")}
    for case in schedule(stage):
        row = measure(plan, *case, shared=shared, peers=connections(stage))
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


def validate_memory(snapshots):
    phases = ("start", "upgraded", "after_batch", "assembling", "completed")
    if set(snapshots) != {"ring64", "completion"}:
        raise ValueError("missing completion memory control")
    for snapshot in snapshots.values():
        if set(snapshot) != {"connections", *phases} or snapshot["connections"] != 512:
            raise ValueError("wrong memory probe workload")
        for phase in phases:
            values = snapshot[phase]
            if (set(values) != {"Rss", "Private_Dirty"}
                    or any(type(x) is not int for x in values.values())
                    or not 0 <= values["Private_Dirty"] <= values["Rss"] or not values["Rss"]):
                raise ValueError("invalid resident memory sample")


def groups(data):
    stage, rows, plan = data["stage"], data["rows"], data["placement"]
    driver = data.get("driver", "shared")
    if (driver not in ("shared", "pinned") or stage not in STAGES
            or data["connections"] != connections(stage) or data["seconds"] != SECONDS
            or len(plan["selected"]) != 5 or plan["mode"] not in ("require", "observe")
            or (plan["mode"] == "require" and plan["unisolated"])
            or len(set(plan["selected"] + plan["siblings"])) != 5 + len(plan["siblings"])
            or [(r["trial"], r["size"], r["backend"], r["width"]) for r in rows] != list(schedule(stage))):
        raise ValueError("wrong placement, workload or trial order")
    if any(("shards" in r) != (driver == "pinned") or ("worker_ticks" in r) != (driver == "pinned")
           or "sibling_activity" not in r for r in rows):
        raise ValueError("missing or mixed client measurements")
    if stage == "completion":
        validate_memory(data.get("memory_kib", {}))
    isolation.validate_activity(rows, plan["siblings"])
    result = {}
    for row in rows:
        validate_row(row)
        result.setdefault((row["size"], row["backend"], row["width"]), []).append(row)
    return result


def share(row, field):
    ticks = row["worker_ticks"]
    return ticks[field] / sum(ticks.values())


def core_busy(row):
    # /proc/stat covers the logical CPU, including softirq processing
    # that schedstat may not charge to the worker thread.
    return 1 - share(row, "rest")


def core_cost(row):
    return core_busy(row) * (row["elapsed"] + WARMUP) * 1e9 / (row["count"] + row["warmup_count"])


def comparisons(matrix, stage):
    if stage == "completion":
        pairs = [(("ring64", 4), ("completion", 4))]
    elif stage in CURVES:
        pairs = [(("ring64", 4), (f"ring{n}", 4)) for n in LIMITS if n != 64]
    elif stage == "scale":
        pairs = [(("rattle", a), ("rattle", b)) for a, b in ((1, 2), (2, 3), (2, 4))]
    else:
        pairs = [((name, 4), ("ring64", 4)) for name in ("rattle", "epoll", "ring1")]
    for size in CURVES.get(stage, SIZES):
        for a, b in pairs:
            before, after = matrix[(size, *a)], matrix[(size, *b)]
            rows = [dict(r, version=v) for group, v in ((before, "before"), (after, "after")) for r in group]
            rates = isolation.paired_stats(rows, STAGES[stage])
            cpu, cheaper, latency = paired_costs(rows)
            result = dict(rate=rates.center, wins=sum(y["rps"] > x["rps"] for x, y in zip(before, after)),
                          cpu=cpu, cheaper=cheaper, latency=latency, scatter=rates.scatter, noisy=rates.noisy())
            if "worker_ticks" in before[0]:
                result["core"] = median(core_cost(y) / core_cost(x) for x, y in zip(before, after))
            yield size, a, b, result


def report(data):
    matrix = groups(data)
    if data["stage"] == "completion":
        for name, snapshot in data["memory_kib"].items():
            print(name, snapshot["connections"], "connections, RSS KiB",
                  *(f"{k}={v['Rss']}" for k, v in snapshot.items() if k != "connections"))
    pinned_driver = data.get("driver") == "pinned"
    print(data["placement"]["mode"], data.get("driver", "shared"))
    print("bytes backend clients replies/s p99_us ns/reply thread_busy client_cores peak_wait peak_sibling",
          "core_busy softirq core_ns/reply" if pinned_driver else "")
    for key, rows in sorted(matrix.items()):
        extra = []
        if pinned_driver:
            extra = [f'{median(map(core_busy, rows)):.1%}', f'{median(share(r, "softirq") for r in rows):.1%}',
                     round(median(map(core_cost, rows)))]
        print(*key, round(median(r["rps"] for r in rows)), round(median(r["p99_us"] for r in rows), 1),
              round(cpu_summary(rows)["cpu_ns"]), f'{median(map(busy, rows)):.1%}',
              f'{median(r["client_cpu_ns"] / ((r["elapsed"] + WARMUP) * 1e9) for r in rows):.2f}',
              f'{max(map(isolation.wait_share, rows)):.2%}', f'{max(r["sibling_busy"] for r in rows):.2%}', *extra)
    print("paired changes: bytes from to rate wins thread_ns/reply cheaper p99 relative_MAD",
          "core_ns/reply" if pinned_driver else "")
    for size, a, b, changes in comparisons(matrix, data["stage"]):
        key = 1 if data["stage"] == "scale" else 0
        print(size, a[key], b[key], f'{changes["rate"]-1:+.2%}', changes["wins"],
              f'{changes["cpu"]-1:+.2%}', changes["cheaper"], f'{changes["latency"]-1:+.2%}',
              f'{changes["scatter"]:.2%}', f'{changes["core"]-1:+.2%}' if pinned_driver else "",
              "noisy" if changes["noisy"] else "")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--stage", choices=STAGES)
    source.add_argument("--report", type=Path)
    parser.add_argument("--worker", type=int, default=2)
    parser.add_argument("--clients", default="3-6")
    parser.add_argument("--isolation", choices=("observe", "require"), default="require")
    parser.add_argument("--shared", action="store_true", help="control with one client process allowed on the full mask")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.report:
        data = json.loads(args.report.read_text())
    else:
        stem = f"shared-{args.stage}" if args.shared else args.stage
        data = collect(args.stage, args.worker, args.clients, args.isolation,
                       args.out or Path(f"build/{stem}.json"), args.shared)
    report(data)


if __name__ == "__main__":
    main()
