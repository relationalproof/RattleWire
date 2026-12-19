"""Run the pinned Autobahn WebSocket client against three local echo servers."""
import argparse
import json
import os
import subprocess
import tempfile
from collections import Counter
from contextlib import ExitStack
from pathlib import Path

from check import server

IMAGE = "crossbario/autobahn-testsuite@sha256:519915fb568b04c9383f70a1c405ae3ff44ab9e35835b085239c258b6fac3074"
GROUPS = [f"{i}.*" for i in range(1, 8)]
BACKENDS = {
    "native": ("bazel-bin/ws_echo", 1),
    "epoll": ("bazel-bin/ws_ring", "epoll"),
    "uring": ("bazel-bin/ws_ring", 64),
}
BASELINE = Path("results/autobahn.json")
COUNT = 246


def verdicts(index, agents=BACKENDS, count=COUNT):
    """Keep both verdicts. A correct message with an incorrect close is a failure."""
    if not index or set(index) != set(agents):
        raise ValueError("missing or unexpected backend")
    case_ids = next(iter(index.values())).keys()
    result = {}
    for agent, cases in index.items():
        if len(cases) != count or cases.keys() != case_ids:
            raise ValueError(f"{agent} has an incomplete case set")
        result[agent] = {case: [row["behavior"], row["behaviorClose"]]
                         for case, row in cases.items()}
    return result


def compare(current, previous):
    if current.keys() != previous.keys():
        raise ValueError("case IDs changed")
    failures = []
    for case, pair in current.items():
        if pair != previous[case]:
            print(case, previous[case], "->", pair)
            if pair != ["OK", "OK"]:
                failures.append(case)
    return failures


def repetitions(agent, number):
    # Autobahn indexes results by agent. Give each connection a unique
    # report on the same backend without launching extra server processes.
    return [agent] + [f"{agent}-{i}" for i in range(2, number + 1)]


def run(root, repeat_34=None, backends=BACKENDS):
    with ExitStack() as stack:
        servers = []
        for agent, (binary, mode) in backends.items():
            (ip, port), _ = stack.enter_context(server(binary, workers=mode))
            for name in repetitions(agent, repeat_34 or 1):
                servers.append(dict(agent=name, url=f"ws://{ip}:{port}/ws"))
        spec = {"servers": servers, "outdir": "/reports/output",
                "cases": ["3.4"] if repeat_34 else GROUPS,
                "exclude-cases": [], "exclude-agent-cases": {}}
        (root / "client.json").write_text(json.dumps(spec))
        with (root / "client.log").open("w") as log:
            subprocess.run([
                "docker", "run", "--rm", "--network=host", "--cap-drop=ALL",
                "--user", f"{os.getuid()}:{os.getgid()}", "-v", f"{root}:/reports",
                IMAGE, "wstest", "-m", "fuzzingclient", "-s", "/reports/client.json",
            ], check=True, stdout=log, stderr=subprocess.STDOUT, timeout=300)
    index = json.loads((root / "output/index.json").read_text())
    return verdicts(index, [s["agent"] for s in servers], 1 if repeat_34 else COUNT)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeat-3-4", dest="repeat_34", type=int, metavar="N",
                        help="run only case 3.4 N times per backend and check every verdict")
    parser.add_argument("--capacities", action="store_true",
                        help="test the native servers built by tools/build-capacities")
    args = parser.parse_args()
    repeat = args.repeat_34
    backends = BACKENDS
    if args.capacities:
        from benchmarks.capacity import ROOT, SIZES
        backends = {f"native-{n}": (str(ROOT / str(n) / "ws_echo"), 1) for n in SIZES}
    if repeat is not None and repeat < 1:
        parser.error("repeat count must be positive")
    Path("build").mkdir(exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="autobahn-", dir="build")).resolve()
    print("Logs and full reports in", root, flush=True)
    results = run(root, repeat, backends)
    (root / "verdicts.json").write_text(json.dumps(results, indent=2, sort_keys=True) + "\n")
    baseline = json.loads(BASELINE.read_text())
    if baseline["image"] != IMAGE or baseline["cases"] != GROUPS:
        raise ValueError("baseline belongs to another suite or selection")
    expected = baseline["verdicts"]
    if repeat:
        expected = {"3.4": expected["3.4"]}
    failures = []
    for agent in backends:
        counts = Counter()
        for name in repetitions(agent, repeat or 1):
            cases = results[name]
            counts.update(map(tuple, cases.values()))
            failed = compare(cases, expected)
            if failed:
                print(name, "unexpected verdicts", failed)
            failures.extend(failed)
        print(agent, counts, flush=True)
    if failures:
        raise SystemExit(f"Unexpected verdicts in {len(failures)} backend cases")


if __name__ == "__main__":
    main()
