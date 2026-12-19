"""Compare per-trial sibling ticks with NIC IRQ and NET_RX activity."""
import argparse
import json
from pathlib import Path
from statistics import median

from benchmarks.compare import summarize
from benchmarks.confirm_capacity import validate_intervals
from benchmarks.irq_watch import INTERVAL_MS
from benchmarks.isolation import BUSY_FIELDS, SCHEDULING_LIMIT
from benchmarks.sensor_report import association, sensitivity


def read_trace(path):
    with path.open() as lines:
        meta = json.loads(next(lines, "null"))
        records = [json.loads(line) for line in lines]
    if (not isinstance(meta, dict) or meta.get("interval_ms") != INTERVAL_MS
            or meta.get("counters") != ["nic_irq", "NET_RX"]
            or any(type(meta.get(k)) is not int or meta[k] < 0 for k in ("observer", "cpu"))
            or meta["observer"] == meta["cpu"] or len(records) < 2):
        raise ValueError("invalid IRQ trace metadata or missing samples")
    previous = None
    for record in records:
        if (not isinstance(record, list) or len(record) != 5 or type(record[2]) is not bool
                or any(type(record[k]) is not int or record[k] < 0 for k in (0, 1, 3, 4))
                or record[0] > record[1]):
            raise ValueError("invalid IRQ sample")
        if previous and (previous[1] >= record[0] or previous[3] > record[3] or previous[4] > record[4]):
            raise ValueError("overlapping IRQ samples or decreasing counters")
        previous = record
    return meta, records


def rates(row, records):
    # Tick deltas bracket the entire client process, including warmup.
    selected = [r for r in records if row["launch_ns"] <= r[0] and r[1] <= row["finish_ns"]]
    times = [row["launch_ns"], *(r[0] for r in selected), row["finish_ns"]]
    if len(selected) < 2 or any(b - a > 1_500_000_000 for a, b in zip(times, times[1:])):
        raise ValueError("incomplete IRQ coverage")
    if not all(r[2] for r in selected):
        raise ValueError("IRQ target changed during trial")
    first, last = selected[0], selected[-1]
    seconds = (last[0] - first[0]) / 1e9
    return tuple((last[k] - first[k]) / seconds for k in (3, 4))


def report(data, meta, records):
    summarize(data)
    validate_intervals(data["rows"])
    plan = data["isolation"]
    cpu = str(meta["cpu"])
    if (data["seconds"] != 10 or meta["cpu"] not in plan["siblings"]
            or meta["observer"] in plan["selected"] + plan["siblings"]
            or "sibling_ticks" not in data["rows"][0]):
        raise ValueError("expected ten-second trials with matching sibling ticks and off-core observer")
    rows = data["rows"]
    busy = [r["sibling_activity"][cpu] for r in rows]
    irq, receive = zip(*(rates(r, records) for r in rows))
    print(f"CPU {cpu} across {len(rows)} trials, median / peak",
          f"busy {median(busy):.2%} / {max(busy):.2%},",
          f"NIC IRQ/s {median(irq):.1f} / {max(irq):.1f},",
          f"NET_RX/s {median(receive):.1f} / {max(receive):.1f}")
    peaks = {v.index(max(v)) for v in (busy, irq, receive)}
    for index, row in enumerate(rows):
        if index in peaks or busy[index] > SCHEDULING_LIMIT:
            ticks = row["sibling_ticks"][cpu]
            print(f"  Trial {row['trial']} {row['version']}", *row["case"][2:],
                  f"busy {busy[index]:.2%}, NIC IRQ/s {irq[index]:.1f}, NET_RX/s {receive[index]:.1f}",
                  *(f"{k}={ticks[k]}" for k in (*BUSY_FIELDS, "rest")))
    return list(zip(busy, irq, receive))


def tick_summary(rows, cpu):
    """Combine only disjoint client intervals, independent of input file order."""
    validate_intervals(sorted(rows, key=lambda row: row["launch_ns"]))
    return {key: sum(row["sibling_ticks"][str(cpu)][key] for row in rows)
            for key in BUSY_FIELDS}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace", type=Path)
    parser.add_argument("stages", nargs="+", type=Path)
    args = parser.parse_args()
    meta, records = read_trace(args.trace)
    rows = []
    observations = []
    for path in args.stages:
        data = json.loads(path.read_text())
        print(path.name)
        observations.extend(report(data, meta, records))
        rows.extend(data["rows"])
    totals = tick_summary(rows, meta["cpu"])
    print(f"CPU {meta['cpu']} across {len(rows)} trials, {sum(totals.values())} busy ticks",
          *(f"{k}={v}" for k, v in totals.items()))
    busy, irq, receive = zip(*observations)
    for label, values in (("NIC IRQ/s", irq), ("NET_RX/s", receive)):
        print(label, f"median {median(values):.1f}, busy correlation {association(busy, values)},",
              f"leave-one-trial-out range {sensitivity(busy, values)}")


if __name__ == "__main__":
    main()
