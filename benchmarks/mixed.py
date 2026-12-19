"""Measure the receive-capacity tradeoff at fixed batched-message shares."""
import argparse
import json
import subprocess
import sys
import tempfile
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from typing import NamedTuple

from benchmarks.compare import report, summarize
from benchmarks.isolation import paired_stats
from benchmarks.confirm_capacity import validate_intervals
from benchmarks.metrics import binary_hashes, check_binaries

PROFILES = ((4096, 2), (1024, 8))
SHARES = (0, 50, 10, 75, 25, 100)
PATHS = {"ws_echo": Path("bazel-bin/ws_echo"), "load": Path("build/load")}


def stages():
    # Interleave payload sizes and avoid a monotone share/temperature trend.
    for percent in SHARES:
        for size, batch in PROFILES:
            yield size, batch, percent


class Finding(NamedTuple):
    rate: float
    wins: int
    cpu: float
    single_p99: float | None
    batch_p99: float | None

    def useful(self):
        return (self.rate >= 1.05 and self.wins >= 5
                and all(ratio is None or ratio <= 1.05 for ratio in (self.single_p99, self.batch_p99)))


def finding(data):
    stats = summarize(data)
    case = tuple(data["cases"][0])
    before, after = (stats[case, version] for version in ("before", "after"))
    paired = paired_stats(data["rows"], data["rounds"])

    def ratio(key):
        return after[key] / before[key] if key in before else None

    return Finding(paired.center, after["wins"], ratio("cpu_ns"),
                   ratio("single_p99_us"), ratio("batch_p99_us"))


def threshold(points):
    # A missing or noisy point interrupts the series. Do not interpolate.
    result = None
    for percent in sorted(SHARES, reverse=True):
        point = points.get(percent)
        if point is None or not point.useful():
            break
        result = percent
    return result


def overview(results):
    def change(ratio):
        return "-" if ratio is None else f"{ratio - 1:+.2%}"

    for size, batch in PROFILES:
        print(f"{size} bytes, batch {batch}")
        print("share  paired_rate  wins  worker_cpu  single_p99  batch_p99  useful")
        points = {}
        for percent in sorted(SHARES):
            data = results.get((size, percent, "comparison"))
            if data is None:
                print(f"{percent}%  no passing comparison")
                continue
            item = points[percent] = finding(data)
            print(f"{percent}%  {change(item.rate)}  {item.wins}/6  {change(item.cpu)}  "
                  f"{change(item.single_p99)}  {change(item.batch_p99)}  {item.useful()}")
        first = threshold(points)
        print("Lowest qualifying share through 100%", "none" if first is None else f"{first}%")


def run(directory, worker=None, client=None, *, quiet=False):
    replay = worker is None
    manifest = directory / "hashes.json"
    if replay:
        hashes = json.loads(manifest.read_text())
    else:
        hashes = binary_hashes(PATHS)
        manifest.write_text(json.dumps(hashes, indent=2) + "\n")
    environment = None
    previous = 0
    status = set()
    results = {}
    for size, batch, percent in stages():
        case = ["ws_echo", 1, size, batch, percent]
        for kind, before in (("control", 8256), ("comparison", 8192)):
            path = directory / f"{size}-{percent}-{kind}.json"
            if not quiet:
                print(path, flush=True)
            if not replay:
                check_binaries(PATHS, hashes)
                cmd = [sys.executable, "-B", "compare.py", "--isolation", "require",
                       "--first-cpu", str(worker), "--clients", str(client),
                       "--case", str(size), str(batch), "--batch-percent", str(percent),
                       "--receive-capacities", str(before), "8256", "--connections", "32",
                       "--rounds", "6", "--seconds", "10", "--timestamps", "--out", str(path)]
                code = subprocess.run(cmd).returncode
                if code not in (0, 1, 3) or not path.exists():
                    raise SystemExit(code or 2)
            data = json.loads(path.read_text())
            if (data["cases"] != [case] or data["seconds"] != 10 or data["rounds"] != 6
                    or data["connections"] != 32 or data["isolation"]["mode"] != "require"
                    or len(data["isolation"]["selected"]) != 2 or data["perf"]
                    or data["fragment_after"] or data["fragment_both"] or data["streaming_memory"]
                    or data["sha256"]["before"] != hashes
                    or data["receive_capacities"] != dict(before=before, after=8256)):
                raise ValueError("mixed workload or binary mismatch")
            if environment is None:
                environment = data["kernel"], data["isolation"]
            if environment != (data["kernel"], data["isolation"]):
                raise ValueError("mixed placement changed")
            previous = validate_intervals(data["rows"], previous)
            try:
                with redirect_stdout(StringIO() if quiet or not replay else sys.stdout):
                    report(data)
                verified = 0
            except SystemExit as error:
                verified = error.code
            if not replay and code != verified:
                raise ValueError("live status does not match saved results")
            code = verified
            if code:
                status.add(code)
                if kind == "control" and (directory / f"{size}-{percent}-comparison.json").exists():
                    raise ValueError("unexpected comparison after failed control")
                break
            results[size, percent, kind] = data
    overview(results)
    if status:
        raise SystemExit(1 if 1 in status else 3)
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", type=int)
    parser.add_argument("--client", type=int)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--summary-only", action="store_true", help="show only the mixed report on replay")
    args = parser.parse_args()
    if args.report:
        run(args.report, quiet=args.summary_only)
    else:
        if args.summary_only:
            parser.error("--summary-only requires --report")
        if args.worker is None or args.client is None:
            parser.error("supply --worker and --client or --report")
        directory = Path(tempfile.mkdtemp(prefix="mixed-", dir="build"))
        print("Mixed results", directory, flush=True)
        run(directory, args.worker, args.client)


if __name__ == "__main__":
    main()
