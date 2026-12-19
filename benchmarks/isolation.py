"""Scheduler isolation and paired throughput checks for the native Linux worker."""
import os
import re
from pathlib import Path
from statistics import median
from typing import NamedTuple

SYS = Path("/sys/devices/system/cpu")
PARTITIONS = Path("/sys/fs/cgroup/cpuset.cpus.isolated")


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


def snapshot(plan):
    siblings = set(plan["siblings"])
    ticks = {}
    if siblings:
        for line in Path("/proc/stat").read_text().splitlines():
            name, *fields = line.split()
            if name.startswith("cpu") and name[3:].isdigit() and int(name[3:]) in siblings:
                # guest and guest_nice are already counted in user and nice.
                user, nice, system, idle, iowait, irq, softirq, steal = map(int, fields[:8])
                busy = user + nice + system + irq + softirq + steal
                ticks[int(name[3:])] = (busy, idle + iowait)
    if ticks.keys() != siblings:
        raise ValueError("missing SMT sibling in /proc/stat")
    return ticks


def sibling_busy(start, end):
    if start.keys() != end.keys():
        raise ValueError("SMT topology changed")
    peak = 0
    for cpu, (busy, idle) in end.items():
        active, rest = busy - start[cpu][0], idle - start[cpu][1]
        if min(active, rest) < 0 or active + rest == 0:
            raise ValueError("invalid sibling time delta")
        peak = max(peak, active / (active + rest))
    return peak


class PairedStats(NamedTuple):
    center: float
    scatter: float
    busy: float
    wait: float
    slower: int

    def noisy(self):
        return max(self.wait, self.busy) > .05 or self.scatter > .03

    def stable_control(self):
        return not self.noisy() and .95 <= self.center <= 1.05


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
    wait = max(r["runqueue_ns"] / (r["cpu_ns"] + r["runqueue_ns"]) for r in rows)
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
    if "regression" in status:
        raise SystemExit(1)
    if "inconclusive" in status:
        raise SystemExit(3)
