"""Check a repeat on different physical cores against a strict reference run."""
import argparse
import json
import sys
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

from benchmarks import irq_report, select_cores
from benchmarks.confirm_capacity import PHASES, confirm
from benchmarks.isolation import paired_stats


def validate_selection(plan, previous, current):
    cores = plan["cores"]
    online = [cpu for group in cores for cpu in group]
    allowed = set(plan["allowed"])
    if (not cores or any(not group or sorted(group) != group for group in cores)
            or sorted(cores) != cores or len(online) != len(set(online))
            or not allowed <= set(online) or plan["observer"] not in allowed
            or not set(plan["active_targets"]) <= set(online)):
        raise ValueError("invalid selection topology")
    chosen = select_cores.choose(cores, allowed, plan["observer"], plan["exclude"], plan["active_targets"])
    reserved = set(chosen["reserved"])
    if (any(plan[k] != v for k, v in chosen.items())
            or current["selected"] != [chosen["worker"], chosen["client"]]
            or reserved != set(current["selected"] + current["siblings"])):
        raise ValueError("selection differs from actual placement")
    for placement in (previous, current):
        complete = {n for group in cores if set(group).intersection(placement["selected"]) for n in group}
        if complete != set(placement["selected"] + placement["siblings"]):
            raise ValueError("CPU topology differs across runs")
    if reserved.intersection(previous["selected"] + previous["siblings"]):
        raise ValueError("benchmark cores overlap the reference")
    deltas = plan["interrupt_deltas"]
    if (set(deltas) != {str(n) for n in online}
            or any(type(n) is not int or n < 0 for n in deltas.values())):
        raise ValueError("invalid per-CPU interrupt deltas")
    if any(deltas[str(n)] for n in reserved):
        raise ValueError("network interrupts reached a reserved core")


def load_stages(directory):
    # Each run must pass its own gate before comparing across placements.
    output = StringIO()
    try:
        with redirect_stdout(output):
            return confirm(directory, long_run=True)
    except SystemExit:
        print(output.getvalue(), file=sys.stderr)
        raise


def network_activity(plan, meta, samples, rows):
    cpu = meta["cpu"]
    if cpu not in plan["active_targets"] or meta["observer"] != plan["observer"]:
        raise ValueError("IRQ observer does not match the selection")
    if samples[-1][3] - samples[0][3] > plan["interrupt_deltas"][str(cpu)]:
        raise ValueError("NIC IRQ trace exceeds the interrupt audit")
    irq, receive = zip(*(irq_report.rates(row, samples) for row in rows))
    print(f"Reserved CPUs {plan['reserved']} recorded zero network device IRQs")
    print(f"CPU {cpu} peak trial rates in events/s, NIC IRQ {max(irq):.1f}, NET_RX {max(receive):.1f}")
    start, finish = max(zip(samples, samples[1:]), key=lambda pair: pair[1][3] - pair[0][3])
    print(f"Largest NIC IRQ count between polls {finish[3] - start[3]} "
          f"in {(finish[0] - start[0]) / 1e9:.4f} s")
    for row in rows:
        if row["launch_ns"] <= start[0] and finish[1] <= row["finish_ns"]:
            print("  Enclosing trial", row["trial"], row["version"], *row["case"][2:],
                  *(f"CPU {n} busy {fraction:.2%}" for n, fraction in row["sibling_activity"].items()))


def report(reference, repeat):
    first = load_stages(reference)
    second = load_stages(repeat)
    old = first["single", "control"]
    new = second["single", "control"]
    if ("receive_capacities" not in old or "receive_capacities" not in new
            or old["kernel"] != new["kernel"]
            or old["sha256"] != new["sha256"]):
        raise ValueError("expected the same kernel, native server and client")
    plan = json.loads((repeat / "selection.json").read_text())
    validate_selection(plan, old["isolation"], new["isolation"])
    meta, samples = irq_report.read_trace(repeat / "irq.jsonl")
    rows = [row for stage in second.values() for row in stage["rows"]]
    network_activity(plan, meta, samples, rows)
    for phase, cases in PHASES:
        for size, batch in cases:
            print(size, batch)
            for stages in (first, second):
                data = stages[phase, "comparison"]
                trials = [r for r in data["rows"] if r["case"][2:] == [size, batch]]
                stats = paired_stats(trials, data["rounds"])
                print(f"  CPUs {data['isolation']['selected']} paired {stats.center - 1:+.3%}, "
                      f"relative MAD {stats.scatter:.2%}, peak sibling busy {stats.busy:.2%}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference", type=Path)
    parser.add_argument("repeat", type=Path)
    args = parser.parse_args()
    report(args.reference, args.repeat)


if __name__ == "__main__":
    main()
