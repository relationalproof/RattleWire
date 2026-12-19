"""Align a same-host sensor trace with ten-second capacity trials."""
import argparse
import json
from pathlib import Path
from statistics import StatisticsError, correlation, mean, median

from benchmarks.compare import summarize
from benchmarks.confirm_capacity import validate_intervals
from benchmarks.isolation import cpus, paired_stats
from benchmarks.sensors import INTERVAL_MS


def read_trace(path):
    with path.open() as lines:
        meta = json.loads(next(lines, "null"))
        samples = [json.loads(line) for line in lines]
    if (not isinstance(meta, dict) or meta.get("interval_ms") != INTERVAL_MS
            or meta.get("frequency") != "cpuinfo_avg_freq" or meta.get("temperature") != "k10temp/Tctl"
            or any(type(meta.get(k)) is not int or meta[k] < 0 for k in ("worker", "client", "observer"))
            or len({meta["worker"], meta["client"], meta["observer"]}) != 3):
        raise ValueError("invalid sensor metadata")
    previous = -1
    for sample in samples:
        if not isinstance(sample, list) or len(sample) != 5:
            raise ValueError("invalid sensor record")
        start, end, worker, client, temp = sample
        if type(start) is not int or type(end) is not int or not previous < start <= end:
            raise ValueError("invalid sensor timestamps")
        previous = end
        if (sample[2:] != [None] * 3 and
                (any(type(v) is not int for v in sample[2:]) or min(worker, client) <= 0)):
            raise ValueError("invalid sensor values")
    return meta, samples


def window(row, samples):
    # load.go schedules the stop after startup, 350 ms warmup and 10 s.
    # Even with unknown launch and teardown costs, its timed interval
    # contains [process exit - 10 s, process launch + 10.35 s].
    left = row["finish_ns"] - 10_000_000_000
    right = row["launch_ns"] + 10_350_000_000
    if not 9_000_000_000 <= right - left <= 10_000_000_000:
        raise ValueError("insufficient timed interval")
    selected = [s for s in samples if left <= s[0] and s[1] <= right and s[2] is not None]
    times = [left, *(s[0] for s in selected), right]
    # Allow one missed poll and half a period of scheduler jitter.
    max_gap_ns = 2.5 * INTERVAL_MS * 1_000_000
    if any(b - a > max_gap_ns for a, b in zip(times, times[1:])):
        raise ValueError("gap in timed sensor coverage")
    return selected


def trial_means(selected):
    return tuple(mean(sample[i] for sample in selected) / 1000 for i in (2, 3, 4))


def paired_changes(rows, windows):
    """Use within-round differences so alternating order is preserved."""
    pairs = {}
    for row, selected in zip(rows, windows):
        worker, client, temp = trial_means(selected)
        pairs[row["trial"], row["version"]] = row["rps"], worker, client, temp
    changes = []
    for trial in range(1, len(rows) // 2 + 1):
        before = pairs[trial, "before"]
        after = pairs[trial, "after"]
        changes.append([after[i] / before[i] - 1 for i in range(3)] + [after[3] - before[3]])
    return changes


def association(rates, values):
    try:
        return f"{correlation(rates, values):+.2f}"
    except StatisticsError:
        return "n/a"


def sensitivity(rates, values):
    """Show how far the correlation moves when any one observation is omitted."""
    if len(rates) < 3:
        return "n/a"
    try:
        estimates = [correlation(rates[:i] + rates[i+1:], values[:i] + values[i+1:])
                     for i in range(len(rates))]
    except StatisticsError:
        return "n/a"
    return f"{min(estimates):+.2f}..{max(estimates):+.2f}"


def report(data, meta, samples):
    summarize(data)
    validate_intervals(data["rows"])
    plan = data["isolation"]
    if (data["seconds"] != 10 or meta["worker"] != data["first_cpu"]
            or {meta["client"]} != cpus(data["clients"])
            or plan["selected"] != [meta["worker"], meta["client"]]
            or meta["observer"] in plan["siblings"]):
        raise ValueError("sensor placement or duration mismatch")
    for case in data["cases"]:
        rows = [r for r in data["rows"] if r["case"] == case]
        stats = paired_stats(rows, data["rounds"])
        windows = [window(row, samples) for row in rows]
        changes = paired_changes(rows, windows)
        rates, workers, clients, temps = zip(*changes)
        print(*case, f"paired {stats.center - 1:+.2%}, relative MAD {stats.scatter:.2%}, "
              f"peak wait {stats.wait:.2%}, sibling busy {stats.busy:.2%}")
        print("  samples", sum(map(len, windows)), "range of trial means",
              *(f"{name} {min(values):.2f}..{max(values):.2f}" for name, values in
                zip(("worker MHz", "client MHz", "Tctl C"), zip(*map(trial_means, windows)))))
        print("  median paired changes", f"worker {median(workers):+.2%}, "
              f"client {median(clients):+.2%}, Tctl {median(temps):+.2f} C")
        print("  paired rate correlation", f"worker {association(rates, workers)}, "
              f"client {association(rates, clients)}, Tctl {association(rates, temps)}")
        print("  leave-one-pair-out range", f"worker {sensitivity(rates, workers)}, "
              f"client {sensitivity(rates, clients)}, Tctl {sensitivity(rates, temps)}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace", type=Path)
    parser.add_argument("stages", nargs="+", type=Path)
    args = parser.parse_args()
    meta, samples = read_trace(args.trace)
    for path in args.stages:
        print(path.name)
        report(json.loads(path.read_text()), meta, samples)


if __name__ == "__main__":
    main()
