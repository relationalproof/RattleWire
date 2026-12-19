"""Confirm the 8,256-byte candidate using a same-binary control on reserved CPUs."""
import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

from benchmarks.capacity import ROOT
from benchmarks.compare import report
from benchmarks.metrics import binary_hashes, check_binaries

SINGLE = [(4096, 1)]
BATCHES = [(4096, 2), (1024, 8), (64, 64), (64, 118)]
PHASES = [("single", SINGLE), ("batches", BATCHES)]


def verify_workload(data, cases, hashes, control):
    """Reject mismatched or partial input before replaying the strict checks."""
    expected = [["ws_echo", 1, size, batch] for size, batch in cases]
    before = "8256" if control else "8192"
    if (data["cases"] != expected or data.get("cache")
            or data["connections"] != 32 or data["seconds"] != 2 or data["rounds"] != 6
            or data["fragment_after"] or data["fragment_both"] or data["perf"]):
        raise ValueError("incorrect capacity test configuration")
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


def confirm(directory, worker=None, clients=None):
    replay = worker is None
    paths = {n: ROOT / n / "ws_echo" for n in ("8192", "8256")}
    paths["load"] = Path("build/load")
    if replay:
        hashes = json.loads((directory / "hashes.json").read_text())
    else:
        hashes = binary_hashes(paths)
        (directory / "hashes.json").write_text(json.dumps(hashes, indent=2) + "\n")
    if hashes["8192"] == hashes["8256"]:
        raise ValueError("baseline and candidate binaries are identical")
    environment = None
    for name, cases in PHASES:
        for control in (True, False):
            dest = directory / f"{name}-{'control' if control else 'comparison'}.json"
            print(dest, flush=True)
            if not replay:
                check_binaries(paths, hashes)
                cmd = [sys.executable, "-B", "compare.py", "--isolation", "require",
                       "--baseline", str(paths["8256" if control else "8192"].parent),
                       "--candidate", str(paths["8256"].parent), "--first-cpu", str(worker),
                       "--clients", clients, "--connections", "32", "--rounds", "6",
                       "--seconds", "2", "--out", str(dest)]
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
            verify_workload(data, cases, hashes, control)
            if replay:
                report(data)
    print("All four stages passed.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", type=int)
    parser.add_argument("--clients")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    if args.report:
        confirm(args.report)
    else:
        if args.worker is None or not args.clients:
            parser.error("provide --worker and --clients or --report")
        if not (ROOT / "8256/ws_echo").is_file() or not (ROOT / "8192/ws_echo").is_file():
            parser.error("build the native servers with ./tools/build-capacities first")
        if not Path("build/load").is_file():
            parser.error("run ./tools/build-load first")
        directory = Path(tempfile.mkdtemp(prefix="confirm-", dir=ROOT))
        print("Capacity results", directory, flush=True)
        confirm(directory, args.worker, args.clients)


if __name__ == "__main__":
    main()
