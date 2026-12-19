"""Collect Linux CPU frequency and AMD Tctl outside a two-core benchmark."""
import argparse
import errno
import json
import os
import time
from pathlib import Path

from benchmarks.isolation import SYS, cpus

INTERVAL_MS = 250


def sensor_files(worker, client, hwmon=Path("/sys/class/hwmon")):
    temperatures = [label.with_name(label.name.replace("_label", "_input"))
                    for chip in hwmon.glob("hwmon*")
                    if (chip / "name").read_text().strip() == "k10temp"
                    for label in chip.glob("temp*_label")
                    if label.read_text().strip() == "Tctl"]
    if len(temperatures) != 1:
        raise ValueError("expected exactly one k10temp Tctl sensor")
    return [SYS / f"cpu{cpu}/cpufreq/cpuinfo_avg_freq" for cpu in (worker, client)] + temperatures


def collect(worker, client, observer, output):
    reserved = set()
    for cpu in (worker, client):
        siblings = cpus((SYS / f"cpu{cpu}/topology/thread_siblings_list").read_text().strip())
        if cpu in reserved or observer in siblings:
            raise ValueError("worker, client and observer need separate physical cores")
        reserved.update(siblings)
    if observer not in os.sched_getaffinity(0):
        raise ValueError("observer CPU outside current affinity")
    os.sched_setaffinity(0, {observer})
    files = sensor_files(worker, client)
    meta = dict(worker=worker, client=client, observer=observer, interval_ms=INTERVAL_MS,
                frequency="cpuinfo_avg_freq", temperature="k10temp/Tctl")
    with output.open("x") as stream:
        print(json.dumps(meta), file=stream)
        while True:
            start = time.monotonic_ns()
            try:
                values = [int(path.read_text()) for path in files]
            except OSError as error:
                if error.errno not in (errno.EAGAIN, errno.EBUSY):
                    raise
                # An idle CPU can temporarily have no frequency estimate.
                values = [None] * 3
            end = time.monotonic_ns()
            print(json.dumps([start, end, *values]), file=stream, flush=True)
            time.sleep(max(0, INTERVAL_MS / 1000 - (end - start) / 1e9))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", required=True, type=int)
    parser.add_argument("--client", required=True, type=int)
    parser.add_argument("--observer", required=True, type=int)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    collect(args.worker, args.client, args.observer, args.out)


if __name__ == "__main__":
    main()
