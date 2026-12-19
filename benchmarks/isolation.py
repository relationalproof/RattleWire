"""Scheduler isolation and paired throughput checks for the native Linux worker."""
import os
import re
from pathlib import Path
from statistics import median
from typing import NamedTuple

SYS = Path("/sys/devices/system/cpu")
PARTITIONS = Path("/sys/fs/cgroup/cpuset.cpus.isolated")
SCHEDULING_LIMIT = .05


def cpus(spec):
    result = set()
    for part in spec.split(","):
        if not re.fullmatch(r"[0-9]+(?:-[0-9]+)?", part):
            raise ValueError(f"invalid CPU list {spec!r}")
        ends = part.split("-")
        lo, hi = int(ends[0]), int(ends[-1])
        if lo > hi or hi > 1048575:
            raise ValueError(f"invalid CPU range {part}")
        result.update(range(lo, hi + 1))
    return result


def placement(worker, clients, mode):
    selected = [worker, *sorted(cpus(clients))]
    online = cpus((SYS / "online").read_text().strip())
    if not set(selected) <= online & os.sched_getaffinity(0):
        raise ValueError("requested CPUs must be online and in the process affinity mask")
    cores = set()
    for cpu in selected:
        path = SYS / f"cpu{cpu}/topology/thread_siblings_list"
        siblings = cpus(path.read_text().strip()) & online
        if cpu not in siblings or cores & siblings:
            raise ValueError("choose one logical CPU per physical core across worker and clients")
        cores.update(siblings)
    isolated = set()
    for path in (SYS / "isolated", PARTITIONS):
        if path.exists() and (value := path.read_text().strip()):
            isolated.update(cpus(value))
    missing = sorted(cores - isolated)
    if mode == "require" and missing:
        raise ValueError(f"no scheduler isolation for CPUs {missing}, including SMT siblings")
    return dict(mode=mode, selected=selected, siblings=sorted(cores - set(selected)),
                unisolated=missing)


BUSY_FIELDS = ("user", "nice", "system", "irq", "softirq", "steal")


def tick_snapshot(plan):
    siblings = set(plan["siblings"])
    ticks = {}
    if siblings:
        for line in Path("/proc/stat").read_text().splitlines():
            name, *fields = line.split()
            if name.startswith("cpu") and name[3:].isdigit() and int(name[3:]) in siblings:
                # guest and guest_nice are already counted in user and nice.
                user, nice, system, idle, iowait, irq, softirq, steal = map(int, fields[:8])
                ticks[int(name[3:])] = dict(user=user, nice=nice, system=system, irq=irq,
                                            softirq=softirq, steal=steal, rest=idle + iowait)
    if ticks.keys() != siblings:
        raise ValueError("missing SMT sibling in /proc/stat")
    return ticks


def totals(ticks):
    return {cpu: (sum(values[key] for key in BUSY_FIELDS), values["rest"])
            for cpu, values in ticks.items()}


def snapshot(plan):
    return totals(tick_snapshot(plan))


def tick_deltas(start, end):
    if start.keys() != end.keys():
        raise ValueError("SMT topology changed")
    return {str(cpu): {k: final[k] - initial for k, initial in start[cpu].items()}
            for cpu, final in end.items()}


def validate_ticks(ticks, activity):
    if not isinstance(ticks, dict) or ticks.keys() != activity.keys():
        raise ValueError("inconsistent sibling tick CPUs")
    for cpu, values in ticks.items():
        if (not isinstance(values, dict) or set(values) != {*BUSY_FIELDS, "rest"}
                or any(type(v) is not int or v < 0 for v in values.values())
                or not sum(values.values())
                or (sum(values[k] for k in BUSY_FIELDS) / sum(values.values()) != activity[cpu])):
            raise ValueError("inconsistent sibling tick counts")


def sibling_activity(start, end):
    if start.keys() != end.keys():
        raise ValueError("SMT topology changed")
    activity = {}
    for cpu, (busy, idle) in end.items():
        active, rest = busy - start[cpu][0], idle - start[cpu][1]
        if min(active, rest) < 0 or active + rest == 0:
            raise ValueError("invalid sibling time delta")
        activity[str(cpu)] = active / (active + rest)
    return activity


def sibling_busy(start, end):
    return max(sibling_activity(start, end).values(), default=0)


def validate_activity(rows, siblings):
    # Older archives recorded only the maximum across all siblings.
    detailed = any("sibling_ticks" in row for row in rows)
    if not detailed and not any("sibling_activity" in row for row in rows):
        return
    expected = {str(cpu) for cpu in siblings}
    for row in rows:
        activity = row.get("sibling_activity")
        if (not isinstance(activity, dict) or set(activity) != expected
                or any(type(v) not in (float, int) or not 0 <= v <= 1 for v in activity.values())
                or max(activity.values(), default=0) != row["sibling_busy"]):
            raise ValueError("inconsistent per-CPU sibling activity")
        if detailed:
            validate_ticks(row.get("sibling_ticks"), activity)


class PairedStats(NamedTuple):
    center: float
    scatter: float
    busy: float
    wait: float
    slower: int

    def noisy(self):
        return max(self.wait, self.busy) > SCHEDULING_LIMIT or self.scatter > .03

    def stable_control(self):
        return not self.noisy() and .95 <= self.center <= 1.05


def wait_share(row):
    return row["runqueue_ns"] / (row["cpu_ns"] + row["runqueue_ns"])


def paired_stats(rows, rounds):
    """Use one validated workload with both versions present in each round."""
    rates = {(r["trial"], r["version"]): r["rps"] for r in rows}
    ratios = [rates[i, "after"] / rates[i, "before"] for i in range(1, rounds + 1)]
    center = median(ratios)
    scatter = median(abs(x / center - 1) for x in ratios)
    if any(not 0 <= r["sibling_busy"] <= 1 or r["cpu_ns"] <= 0 or r["runqueue_ns"] < 0
           for r in rows):
        raise ValueError("invalid scheduling sample")
    busy = max(r["sibling_busy"] for r in rows)
    wait = max(wait_share(r) for r in rows)
    return PairedStats(center, scatter, busy, wait, sum(x < 1 for x in ratios))


def assess(data):
    """Called after compare.summarize has validated complete pairs and rates."""
    plan = data["isolation"]
    mode = plan["mode"]
    selected = [data["first_cpu"], *sorted(cpus(data["clients"]))]
    cores = selected + plan["siblings"]
    if (mode not in ("require", "observe") or (mode == "require" and plan["unisolated"])
            or plan["selected"] != selected or len(cores) != len(set(cores))
            or not set(plan["unisolated"]) <= set(cores)
            or any(tuple(c[:2]) != ("ws_echo", 1) for c in data["cases"])):
        raise ValueError("invalid isolation status")
    if mode == "require" and (data["rounds"] < 6 or data["rounds"] % 2 or data["seconds"] < 1):
        raise ValueError("require an even number of at least six pairs of at least one second")
    if (data["sha256"]["before"]["load"] != data["sha256"]["after"]["load"]
            or data.get("fragment_after")):
        raise ValueError("isolation comparisons require identical clients and workloads")
    print("CPU placement", plan)
    sizes = data.get("receive_capacities", {})
    control = (data["sha256"]["before"]["ws_echo"] == data["sha256"]["after"]["ws_echo"]
               and sizes.get("before") == sizes.get("after"))
    status = set()
    for case in data["cases"]:
        rows = [row for row in data["rows"] if tuple(row["case"]) == tuple(case)]
        stats = paired_stats(rows, data["rounds"])
        if mode == "observe":
            result = "observed"
        elif stats.noisy():
            result = "inconclusive"
        elif control:
            result = "pass" if stats.stable_control() else "inconclusive"
        elif stats.center < .95:
            result = "regression" if stats.slower * 4 >= 3 * data["rounds"] else "inconclusive"
        else:
            result = "pass"
        status.add(result)
        print(*case, result, f"paired {stats.center - 1:+.1%}, relative MAD {stats.scatter:.1%}, "
              f"peak runnable wait {stats.wait:.1%}, peak sibling busy {stats.busy:.1%}")
        if "sibling_activity" in rows[0]:
            waits = sum(wait_share(row) > SCHEDULING_LIMIT for row in rows)
            details = [f"worker wait {waits}/{len(rows)}"]
            for cpu in plan["siblings"]:
                busy = [r["sibling_activity"][str(cpu)] for r in rows]
                count = sum(value > SCHEDULING_LIMIT for value in busy)
                details.append(f"CPU {cpu} busy {count}/{len(rows)} (peak {max(busy):.1%})")
            print(f"  Trials over {SCHEDULING_LIMIT:.0%} by metric", ", ".join(details))
        for row in rows:
            for cpu, ticks in row.get("sibling_ticks", {}).items():
                if row["sibling_activity"][cpu] > SCHEDULING_LIMIT:
                    print(f"  Trial {row['trial']} {row['version']} CPU {cpu} ticks",
                          *(f"{key}={ticks[key]}" for key in (*BUSY_FIELDS, "rest")))
    if "regression" in status:
        raise SystemExit(1)
    if "inconclusive" in status:
        raise SystemExit(3)


def background(plan, samples):
    """Measure idle-host activity for the selected CPUs and their siblings."""
    import time

    if samples < 1:
        raise ValueError("expected a positive sample count")
    cpuset = plan["selected"] + plan["siblings"]
    target = {"siblings": cpuset}
    history = {cpu: [] for cpu in cpuset}
    start = snapshot(target)
    for _ in range(samples):
        time.sleep(2)
        end = snapshot(target)
        for cpu, busy in sibling_activity(start, end).items():
            history[int(cpu)].append(busy)
        start = end
    return {cpu: dict(mean=sum(values) / samples, peak=max(values),
                      above_limit=sum(value > SCHEDULING_LIMIT for value in values))
            for cpu, values in history.items()}


def main():
    # Keep this module standalone so a remote host can read it on stdin.
    import argparse
    import json

    parser = argparse.ArgumentParser(description="Inspect candidate CPUs without changing scheduler settings")
    parser.add_argument("--worker", type=int, required=True)
    parser.add_argument("--clients", required=True)
    parser.add_argument("--samples", type=int, default=30, help="number of two-second windows")
    args = parser.parse_args()
    try:
        plan = placement(args.worker, args.clients, "observe")
        activity = background(plan, args.samples)
        if plan != placement(args.worker, args.clients, "observe"):
            raise ValueError("placement changed while sampling")
    except ValueError as error:
        parser.error(str(error))
    print(json.dumps(dict(placement=plan, samples=args.samples, activity=activity), indent=2))
    if plan["unisolated"]:
        raise SystemExit(2)
    if any(activity[cpu]["above_limit"] for cpu in plan["siblings"]):
        raise SystemExit(3)


if __name__ == "__main__":
    main()
