"""Choose two whole physical cores away from active Linux network IRQs."""
import argparse
import json
import os
import signal
from pathlib import Path

from benchmarks.isolation import SYS, cpus


def topology():
    online = cpus((SYS / "online").read_text().strip())
    groups = {}
    for cpu in online:
        path = SYS / f"cpu{cpu}/topology/thread_siblings_list"
        groups[cpu] = cpus(path.read_text().strip()) & online
    for cpu, siblings in groups.items():
        if cpu not in siblings or any(groups[n] != siblings for n in siblings):
            raise ValueError("inconsistent CPU topology")
    return sorted(sorted(group) for cpu, group in groups.items() if cpu == min(group))


def network(net=Path("/sys/class/net"), proc=Path("/proc")):
    """Read all device-backed interfaces, including vectors on down links."""
    vectors = {}
    for dev in net.glob("*/device"):
        active = (dev.parent / "operstate").read_text().strip() != "down"
        msi = dev / "msi_irqs"
        irqs = [int(p.name) for p in msi.iterdir()] if msi.is_dir() else []
        if not irqs:
            irqs = [int((dev / "irq").read_text())]
        for irq in irqs:
            if irq <= 0:
                raise ValueError("missing network IRQ")
            vectors[irq] = active or vectors.get(irq, False)
    if not vectors:
        raise ValueError("no network device IRQs found")
    lines = (proc / "interrupts").read_text().splitlines()
    columns = [int(c.removeprefix("CPU")) for c in lines[0].split()]
    result = {}
    for line in lines[1:]:
        name, _, values = line.partition(":")
        if not name.strip().isdigit() or int(name) not in vectors:
            continue
        irq = int(name)
        target = proc / f"irq/{irq}/effective_affinity_list"
        counts = dict(zip(columns, map(int, values.split()[:len(columns)]), strict=True))
        result[irq] = vectors[irq], cpus(target.read_text().strip()), counts
    if result.keys() != vectors.keys():
        raise ValueError("missing network vector in /proc/interrupts")
    return result


def targets(snapshot):
    return sorted({cpu for active, mask, _ in snapshot.values() if active for cpu in mask})


def choose(cores, allowed, observer, exclude, active_targets):
    blocked = set(exclude) | set(active_targets) | {observer}
    candidates = [group for group in cores if set(group) <= allowed and blocked.isdisjoint(group)]
    if len(candidates) < 2:
        raise ValueError("need two complete cores outside excluded CPUs and network IRQ targets")
    first, second = candidates[:2]
    return dict(worker=first[0], client=second[0], reserved=sorted(first + second))


def select(snapshot, observer, exclude):
    cores = topology()
    allowed = os.sched_getaffinity(0)
    if observer not in allowed:
        raise ValueError("observer outside allowed CPUs")
    active_targets = targets(snapshot)
    return dict(cores=cores, allowed=sorted(allowed), observer=observer, exclude=sorted(exclude),
                active_targets=active_targets, vectors=len(snapshot),
                down_vectors=sum(not entry[0] for entry in snapshot.values()),
                **choose(cores, allowed, observer, exclude, active_targets))


def audit(before, after):
    if before.keys() != after.keys():
        raise ValueError("network vectors changed")
    totals = {}
    for irq, (active, mask, counts) in before.items():
        state, target, final = after[irq]
        if (active, mask, counts.keys()) != (state, target, final.keys()):
            raise ValueError("network state, CPU set or IRQ targets changed")
        for cpu, count in counts.items():
            delta = final[cpu] - count
            if delta < 0:
                raise ValueError("network interrupt counter decreased")
            totals[str(cpu)] = totals.get(str(cpu), 0) + delta
    return totals


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--observer", type=int, required=True)
    parser.add_argument("--exclude", type=cpus, default=set())
    parser.add_argument("--audit", type=Path,
                        help="wait for Ctrl-C after selection and save network IRQ deltas to a new file")
    args = parser.parse_args()
    before = network()
    plan = select(before, args.observer, args.exclude)
    print(json.dumps(plan, indent=2), flush=True)
    if args.audit:
        with args.audit.open("x") as output:
            os.sched_setaffinity(0, {args.observer})
            try:
                signal.pause()
            except KeyboardInterrupt:
                pass
            plan["interrupt_deltas"] = audit(before, network())
            print(json.dumps(plan, indent=2), file=output)


if __name__ == "__main__":
    main()
