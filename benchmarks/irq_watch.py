"""Read a single-vector NIC's IRQ and a sibling CPU's softirq counters on Linux."""
import argparse
import json
import os
import time
from pathlib import Path

from benchmarks.isolation import SYS, cpus

INTERVAL_MS = 1000


def counter(path, name, cpu):
    lines = path.read_text().splitlines()
    column = lines[0].split().index(f"CPU{cpu}") + 1
    for line in lines[1:]:
        fields = line.split()
        if fields and fields[0] == f"{name}:":
            return int(fields[column])
    raise ValueError(f"missing counter {name}")


def vector(interface, net=Path("/sys/class/net")):
    if not interface or interface in (".", "..") or "/" in interface:
        raise ValueError("expected a network interface name")
    irqs = list((net / interface / "device/msi_irqs").iterdir())
    if len(irqs) != 1:
        raise ValueError("expected one MSI vector for this interface")
    return int(irqs[0].name)


def sample(cpu, irq, proc=Path("/proc")):
    start = time.monotonic_ns()
    target = cpus((proc / f"irq/{irq}/effective_affinity_list").read_text().strip())
    hardware = counter(proc / "interrupts", irq, cpu)
    receive = counter(proc / "softirqs", "NET_RX", cpu)
    return [start, time.monotonic_ns(), target == {cpu}, hardware, receive]


def collect(interface, cpu, observer, output):
    siblings = cpus((SYS / f"cpu{cpu}/topology/thread_siblings_list").read_text().strip())
    if observer in siblings or observer not in os.sched_getaffinity(0):
        raise ValueError("choose an available observer on another physical core")
    os.sched_setaffinity(0, {observer})
    irq = vector(interface)
    with output.open("x") as stream:
        print(json.dumps(dict(cpu=cpu, observer=observer, interval_ms=INTERVAL_MS,
                              counters=["nic_irq", "NET_RX"])), file=stream)
        while True:
            record = sample(cpu, irq)
            print(json.dumps(record), file=stream, flush=True)
            time.sleep(max(0, INTERVAL_MS / 1000 - (record[1] - record[0]) / 1e9))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--interface", required=True)
    parser.add_argument("--cpu", required=True, type=int)
    parser.add_argument("--observer", required=True, type=int)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    try:
        collect(args.interface, args.cpu, args.observer, args.out)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
