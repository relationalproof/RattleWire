"""Confirm the 8,256-byte candidate using a same-binary control on reserved CPUs."""
import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

from benchmarks.capacity import ROOT
from benchmarks.compare import report, validate_capacities
from benchmarks.metrics import binary_hashes, check_binaries

SINGLE = [(4096, 1)]
BATCHES = [(4096, 2), (1024, 8), (64, 64), (64, 118)]
PHASES = [("single", SINGLE), ("batches", BATCHES)]


def validate_intervals(rows, previous=0):
    """Check ten-second client bounds on a shared monotonic clock."""
    for row in rows:
        start, end = row.get("launch_ns"), row.get("finish_ns")
        if (type(start) is not int or type(end) is not int or start <= previous
                or not 10 <= row["elapsed"] <= (end - start) / 1e9 - .35):
            raise ValueError("invalid ten-second client interval")
        previous = end
    return previous


def verify_workload(data, cases, hashes, control, *, long_run=False):
    """Reject mismatched or partial input before replaying the strict checks."""
    expected = [["ws_echo", 1, size, batch] for size, batch in cases]
    before = "8256" if control else "8192"
    if (data["cases"] != expected or data.get("cache")
            or data["connections"] != 32 or data["seconds"] != (10 if long_run else 2) or data["rounds"] != 6
            or data["fragment_after"] or data["fragment_both"] or data["perf"]):
        raise ValueError("incorrect capacity test configuration")
    if "ws_echo" in hashes:
        if (set(hashes) != {"ws_echo", "load"}
                or data.get("receive_capacities") != dict(before=int(before), after=8256)):
            raise ValueError("incorrect single-binary capacity stage")
        validate_capacities(data)
        if data["sha256"]["before"] != hashes:
            raise ValueError("incorrect capacity binary or load generator")
        return
    if "receive_capacities" in data:
        raise ValueError("unexpected capacity settings for separate builds")
    for version, size in (("before", before), ("after", "8256")):
        if data["sha256"][version] != dict(ws_echo=hashes[size], load=hashes["load"]):
            raise ValueError("incorrect capacity binary or load generator")
    order = []
    for trial in range(1, 7):
        for index, case in enumerate(expected):
            versions = ("before", "after") if (trial + index) % 2 else ("after", "before")
            order.extend((trial, case, v) for v in versions)
    if [(r["trial"], r["case"], r["version"]) for r in data["rows"]] != order:
        raise ValueError("incorrect run order")


def confirm(directory, worker=None, clients=None, *, same_binary=False, long_run=False):
    replay = worker is None
    if same_binary:
        paths = {"ws_echo": Path("bazel-bin/ws_echo")}
    else:
        paths = {n: ROOT / n / "ws_echo" for n in ("8192", "8256")}
    paths["load"] = Path("build/load")
    if replay:
        hashes = json.loads((directory / "hashes.json").read_text())
    else:
        hashes = binary_hashes(paths)
        (directory / "hashes.json").write_text(json.dumps(hashes, indent=2) + "\n")
    if "ws_echo" not in hashes and hashes["8192"] == hashes["8256"]:
        raise ValueError("baseline and candidate binaries are identical")
    environment = None
    last_finish = 0
    stages = {}
    for name, cases in PHASES:
        for control in (True, False):
            dest = directory / f"{name}-{'control' if control else 'comparison'}.json"
            print(dest, flush=True)
            if not replay:
                check_binaries(paths, hashes)
                cmd = [sys.executable, "-B", "compare.py", "--isolation", "require",
                       "--first-cpu", str(worker),
                       "--clients", clients, "--connections", "32", "--rounds", "6",
                       "--seconds", "10" if long_run else "2", "--out", str(dest)]
                if long_run:
                    cmd.append("--timestamps")
                before = "8256" if control else "8192"
                if same_binary:
                    cmd.extend(["--candidate", str(paths["ws_echo"].parent),
                                "--receive-capacities", before, "8256"])
                else:
                    cmd.extend(["--baseline", str(paths[before].parent),
                                "--candidate", str(paths["8256"].parent)])
                for size, batch in cases:
                    cmd.extend(["--case", str(size), str(batch)])
                result = subprocess.run(cmd)
                if result.returncode:
                    raise SystemExit(result.returncode)
            data = json.loads(dest.read_text())
            if environment is None:
                environment = data["kernel"], data["isolation"]
            if (data["kernel"], data["isolation"]) != environment:
                raise ValueError("kernel or CPU placement changed between phases")
            if data["isolation"]["mode"] != "require":
                raise ValueError("capacity confirmation requires isolated CPUs")
            verify_workload(data, cases, hashes, control, long_run=long_run)
            if long_run:
                last_finish = validate_intervals(data["rows"], last_finish)
            if replay:
                report(data)
            stages[name, "control" if control else "comparison"] = data
    print("All four stages passed.")
    return stages


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", type=int)
    parser.add_argument("--clients")
    parser.add_argument("--long", action="store_true",
                        help="run or replay ten-second trials with monotonic client timestamps")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--report", type=Path)
    mode.add_argument("--same-binary", action="store_true",
                      help="run both capacities on bazel-bin/ws_echo")
    args = parser.parse_args()
    if args.report:
        confirm(args.report, long_run=args.long)
    else:
        if args.worker is None or not args.clients:
            parser.error("provide --worker and --clients or --report")
        if args.same_binary:
            if not Path("bazel-bin/ws_echo").is_file():
                parser.error("build //:ws_echo first")
        elif not (ROOT / "8256/ws_echo").is_file() or not (ROOT / "8192/ws_echo").is_file():
            parser.error("build the native servers with ./tools/build-capacities first")
        if not Path("build/load").is_file():
            parser.error("run ./tools/build-load first")
        ROOT.mkdir(parents=True, exist_ok=True)
        directory = Path(tempfile.mkdtemp(prefix="confirm-", dir=ROOT))
        print("Capacity results", directory, flush=True)
        confirm(directory, args.worker, args.clients, same_binary=args.same_binary, long_run=args.long)


if __name__ == "__main__":
    main()
