"""Run the native capacity gate on a dedicated, already isolated Linux host."""
import argparse
import fcntl
import json
import os
import platform
import subprocess
import sys
from pathlib import Path

from benchmarks.confirm_capacity import confirm
from benchmarks.isolation import SYS, cpus, placement
from benchmarks.metrics import binary_hashes

RATTLE_COMMIT = "3237c1496bb7566637d2bacf51c67d8c984d4e56"


def revision(root, expected):
    def git(*args):
        return subprocess.check_output(["git", "-C", root, *args], text=True).strip()

    head = git("rev-parse", "HEAD")
    if head != expected or git("status", "--porcelain", "--untracked-files=normal"):
        raise ValueError(f"expected a clean checkout at {expected} in {root}")
    return head


def host(worker, clients):
    plan = placement(worker, clients, "require")
    if platform.system() != "Linux" or platform.machine() != "x86_64":
        raise ValueError("expected x86-64 Linux")
    info = {}
    for line in Path("/proc/cpuinfo").read_text().splitlines():
        key, _, value = line.partition(":")
        info.setdefault(key.strip(), value.strip())
    if "avx2" not in info.get("flags", "").split():
        raise ValueError("expected AVX2")
    topology = {}
    for cpu in plan["selected"] + plan["siblings"]:
        path = SYS / f"cpu{cpu}"
        governor = path / "cpufreq/scaling_governor"
        topology[str(cpu)] = dict(
            siblings=sorted(cpus((path / "topology/thread_siblings_list").read_text().strip())),
            governor=governor.read_text().strip() if governor.exists() else None)
    return dict(kernel=platform.release(), model=info.get("model name"), placement=plan,
                topology=topology, affinity=sorted(os.sched_getaffinity(0)))


def preflight(worker, clients, commit):
    machine = host(worker, clients)
    if os.geteuid() == 0:
        raise ValueError("run benchmarks as a dedicated unprivileged account")
    rattle = Path(os.getenv("RATTLE_ROOT", "../../rattle/rattle")).resolve()
    source = revision(Path.cwd(), commit)
    compiler = revision(rattle, RATTLE_COMMIT)
    binary = rattle / "build/rattle"
    if not os.access(binary, os.X_OK):
        raise ValueError("build the Rattle compiler before registering the runner")
    return dict(host=machine, source=source, rattle=compiler,
                compiler_sha256=binary_hashes({"rattle": binary})["rattle"],
                go=subprocess.check_output(["go", "version"], text=True).strip(),
                python=platform.python_version())


def run(worker, clients, commit, directory):
    # The runner account can have several independent checkouts.
    with (Path.home() / ".rattlewire-benchmark.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("another benchmark holds the runner lock") from None
        directory.mkdir(parents=True, exist_ok=False)
        state = dict(revision=commit, worker=worker, clients=clients, stage="preflight")
        manifest = directory / "runner.json"

        def record(stage):
            state["stage"] = stage
            manifest.write_text(json.dumps(state, indent=2) + "\n")

        record("preflight")
        initial = preflight(worker, clients, commit)
        state.update(initial)
        record("build")
        subprocess.run(["./tools/build-load"], check=True)
        subprocess.run(["./bazelw", "build", "//:ws_echo", "//:rattlewire"], check=True)
        record("sockets")
        subprocess.run([sys.executable, "-B", "-m", "benchmarks.check_capacity", "--native"], check=True)
        if host(worker, clients) != state["host"]:
            raise ValueError("host changed during build")
        record("measure")
        confirm(directory, worker, clients, same_binary=True)
        record("verify")
        if preflight(worker, clients, commit) != initial:
            raise ValueError("host or toolchain changed during measurement")
        confirm(directory)
        record("complete")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revision", required=True, help="reviewed full RattleWire commit SHA")
    parser.add_argument("--worker", type=int, required=True)
    parser.add_argument("--clients", required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="only verify the machine and checkout")
    mode.add_argument("--out", type=Path, help="fresh directory outside the source tree or under build/")
    args = parser.parse_args()
    try:
        if args.check:
            print(json.dumps(preflight(args.worker, args.clients, args.revision), indent=2))
        else:
            run(args.worker, args.clients, args.revision, args.out)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
