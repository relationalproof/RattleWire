"""Run the pinned Autobahn WebSocket client against three local echo servers."""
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


def verdicts(index):
    """Keep both verdicts. A correct message with an incorrect close is a failure."""
    if set(index) != set(BACKENDS):
        raise ValueError("missing or unexpected backend")
    result = {}
    for agent, cases in index.items():
        if len(cases) != COUNT or cases.keys() != index["native"].keys():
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


def run(root):
    with ExitStack() as stack:
        servers = []
        for agent, (binary, mode) in BACKENDS.items():
            (ip, port), _ = stack.enter_context(server(binary, workers=mode))
            servers.append(dict(agent=agent, url=f"ws://{ip}:{port}/ws"))
        spec = {"servers": servers, "outdir": "/reports/output", "cases": GROUPS,
                "exclude-cases": [], "exclude-agent-cases": {}}
        (root / "client.json").write_text(json.dumps(spec))
        with (root / "client.log").open("w") as log:
            subprocess.run([
                "docker", "run", "--rm", "--network=host", "--cap-drop=ALL",
                "--user", f"{os.getuid()}:{os.getgid()}", "-v", f"{root}:/reports",
                IMAGE, "wstest", "-m", "fuzzingclient", "-s", "/reports/client.json",
            ], check=True, stdout=log, stderr=subprocess.STDOUT, timeout=300)
    return verdicts(json.loads((root / "output/index.json").read_text()))


def main():
    Path("build").mkdir(exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="autobahn-", dir="build")).resolve()
    print("Logs and full reports in", root, flush=True)
    results = run(root)
    (root / "verdicts.json").write_text(json.dumps(results, indent=2, sort_keys=True) + "\n")
    baseline = json.loads(BASELINE.read_text())
    if baseline["image"] != IMAGE or baseline["cases"] != GROUPS:
        raise ValueError("baseline belongs to another suite or selection")
    failures = []
    for agent, cases in results.items():
        print(agent, Counter(map(tuple, cases.values())), flush=True)
        failures.extend(compare(cases, baseline["verdicts"]))
    if failures:
        raise SystemExit(f"Unexpected verdicts in {len(failures)} backend cases")


if __name__ == "__main__":
    main()
