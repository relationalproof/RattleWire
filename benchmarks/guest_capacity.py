"""Replay separate A/A and A/B runs on a partially isolated Linux guest."""
import argparse
import json
from pathlib import Path

from benchmarks.compare import summarize
from benchmarks.confirm_capacity import BATCHES, SINGLE, verify_workload
from benchmarks.isolation import cpus, paired_stats


def review(root, *, single_only=False):
    host = json.loads((root / "host.json").read_text())
    plan = host["placement"]
    worker, client = plan["selected"]
    reserved = cpus(host["isolated"])
    server_core = set(host["topology"][str(worker)])
    client_core = set(host["topology"][str(client)])
    if (plan["mode"] != "observe" or worker not in server_core or client not in client_core
            or server_core & client_core or not server_core <= reserved or client not in reserved
            or set(plan["siblings"]) != (server_core | client_core) - {worker, client}
            or set(plan["unisolated"]) != (server_core | client_core) - reserved):
        raise ValueError("unexpected guest CPU placement")
    hashes = json.loads(Path("results/capacity-probes.json").read_text())["sha256"]
    environment = None
    expected = {"host.json"}
    rows = []
    cases = SINGLE if single_only else SINGLE + BATCHES
    for size, batch in cases:
        case = ("ws_echo", 1, size, batch)
        for stage in ("control", "comparison"):
            name = f"{size}-{batch}-{stage}.json"
            expected.add(name)
            data = json.loads((root / name).read_text())
            load = data["sha256"]["before"]["load"]
            if environment is None:
                environment = (data["kernel"], load)
            if ((data["kernel"], load) != environment or data["isolation"] != plan
                    or data["first_cpu"] != worker or data["clients"] != str(client)):
                raise ValueError(f"unexpected environment in {name}")
            verify_workload(data, [(size, batch)], dict(hashes, load=load), stage == "control")
            summary = summarize(data)
            samples = data["rows"]
            stats = paired_stats(samples, data["rounds"])
            rows.append((size, batch, stage, stats, summary[case, "before"], summary[case, "after"]))
            if stage == "control" and not stats.stable_control():
                break
    if {p.name for p in root.glob("*.json")} != expected:
        raise ValueError("unexpected files or comparison after an unstable control")
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--single-only", action="store_true", help="expect only the 4 KiB follow-up")
    args = parser.parse_args()
    print("VM observations only. No promotion verdict.")
    for size, batch, stage, stats, before, after in review(args.directory, single_only=args.single_only):
        label = ""
        if stage == "control" and not stats.stable_control():
            label = "unstable control, comparison skipped"
        elif stats.noisy():
            label = "noisy comparison"
        print(size, batch, stage, f"paired {stats.center - 1:+.2%}, MAD {stats.scatter:.2%}, "
              f"peak wait {stats.wait:.2%}, sibling {stats.busy:.2%}, "
              f"rate {before['rps']:.0f} -> {after['rps']:.0f}, faster {after['wins']}/6", label)


if __name__ == "__main__":
    main()
