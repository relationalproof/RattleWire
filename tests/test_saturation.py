import json
import struct
import unittest
from collections import Counter
from itertools import permutations
from pathlib import Path
from statistics import median

from benchmarks.limit_plot import render
from benchmarks.saturation import (CURVES, LIMITS, SERVERS, SIZES, STAGES, comparisons, connections,
                                   core_busy, core_cost, groups,
                                   merge, schedule, share, validate_row)


def archive(name):
    return json.loads(Path(f"results/saturation/{name}.json").read_text())


class SaturationTests(unittest.TestCase):
    def test_order_balances_position_and_previous_option(self):
        for stage, rounds in STAGES.items():
            count = 2 if stage == "completion" else 8 if stage in CURVES else 4
            for size in CURVES.get(stage, SIZES):
                series = [(backend, width) for trial, n, backend, width in schedule(stage) if n == size]
                self.assertEqual(len(series), rounds * count)
                for i in range(0, len(series), count * count):
                    rows = [series[j:j+count] for j in range(i, i+count*count, count)]
                    options = set(series)
                    for column in zip(*rows):
                        self.assertEqual(set(column), options)
                    pairs = Counter(pair for row in rows for pair in zip(row, row[1:]))
                    self.assertEqual(pairs, Counter(permutations(options, 2)))

    def test_ring_limits_share_the_host_and_preserve_four_clients(self):
        self.assertEqual(LIMITS, (1, 2, 4, 8, 16, 32, 64, 128))
        for stage, peers, sizes in (("limits", 32, SIZES), ("limits128", 128, (64,))):
            self.assertEqual(connections(stage), peers)
            cases = list(schedule(stage))
            self.assertEqual(len(cases), 64 * len(sizes))
            self.assertEqual({k[1] for k in cases}, set(sizes))
            self.assertEqual({(SERVERS[k], width) for _, _, k, width in cases},
                             {(("bazel-bin/ws_ring", n), 4) for n in LIMITS})

    def test_impossible_cpu_or_client_window(self):
        row = dict(batch=1, fragmented=False, count=100, batches=100, elapsed=2, rps=50,
                   p50_us=1, p95_us=2, p99_us=3, gomaxprocs=2, width=2, warmup_count=5,
                   cpu_ns=2_000_000_000, runqueue_ns=1, client_cpu_ns=3_000_000_000)
        validate_row(row)
        for key, value in (("gomaxprocs", 1), ("runqueue_ns", -1), ("client_cpu_ns", 5_000_000_000),
                           ("cpu_ns", 3_000_000_000), ("count", 10), ("fragmented", True)):
            with self.subTest(key=key), self.assertRaises(ValueError):
                validate_row({**row, key: value})

    def test_merge_pools_raw_latencies_across_unequal_shards(self):
        def output(n, us):
            shard = dict(batch=1, fragmented=False, count=n, batches=n, elapsed=2, rps=n/2,
                         p50_us=us, p95_us=us, p99_us=us, gomaxprocs=1, warmup_count=5,
                         cpu_ns=100, runqueue_ns=0, client_cpu_ns=1200)
            return json.dumps(shard).encode() + b"\n" + struct.pack("<q", us * 1000) * n

        outputs = [output(99, 10), output(1, 80)]
        row = merge(outputs, 2_350_000_000)
        self.assertEqual((row["p99_us"], row["count"], row["rps"]), (10, 100, 50))
        self.assertEqual((row["warmup_count"], row["client_cpu_ns"]), (10, 2400))
        for damaged in (outputs[0][:-1], outputs[0][:-8] + struct.pack("<q", 2000) * 2,
                        outputs[1][:-8] + struct.pack("<q", 1)):
            with self.assertRaises(ValueError):
                merge([damaged], 2_350_000_000)

class ScaleArchiveTests(unittest.TestCase):
    def setUp(self):
        self.scale = archive("scale")

    def test_client_cpu_and_worker_ticks(self):
        shared = archive("shared")
        self.assertEqual(self.scale["placement"], shared["placement"])
        self.assertEqual(self.scale["placement"]["mode"], "require")
        self.assertEqual(self.scale["driver"], "pinned")
        self.assertEqual(len(groups(shared)), 16)
        self.assertNotEqual(shared["sha256"]["build/load"], self.scale["sha256"]["build/load"])
        for name, digest in archive("calls-32")["sha256"].items():
            self.assertEqual(self.scale["sha256"][name], digest)
            self.assertEqual(shared["sha256"][name], digest)
        matrix = groups(self.scale)
        self.assertEqual(len(matrix), 16)
        for size in SIZES:
            rows = matrix[size, "rattle", 2]
            for r in rows:
                self.assertGreater(core_busy(r), .99)
                self.assertGreater(share(r, "softirq"), .3)
                self.assertGreater(core_cost(r), r["cpu_ns"] / (r["warmup_count"] + r["count"]))
                self.assertGreater(r["client_cpu_ns"] / ((r["elapsed"] + .35) * 1e9), 1)
        for _, a, b, changes in comparisons(matrix, "scale"):
            self.assertFalse(changes["noisy"])
            if a[1] == 1:
                self.assertEqual(b[1], 2)
                self.assertEqual(changes["wins"], 4)
                self.assertGreater(changes["rate"], 1.15)
            else:
                self.assertLess(changes["rate"], 1.0)

    def test_reject_conflicting_or_partial_archives(self):
        for damage in (lambda d: d["rows"].pop(),
                       lambda d: d["rows"].reverse(),
                       lambda d: d.update(driver="shared"),
                       lambda d: d["placement"].update(unisolated=[1]),
                       lambda d: d["rows"][0]["worker_ticks"].update(rest=-1),
                       lambda d: d["rows"][0].pop("sibling_activity"),
                       lambda d: d["rows"][1]["shards"].pop(),
                       lambda d: d["rows"][0]["shards"][0].update(elapsed=20),
                       lambda d: d["rows"][0]["shards"][0].update(count=1),
                       lambda d: d["rows"][0]["shards"][0].update(client_cpu_ns=1)):
            with self.subTest(damage=damage), self.assertRaises(ValueError):
                data = archive("scale")
                damage(data)
                groups(data)

    def test_matched_backends_use_identical_client_and_hardware(self):
        data = archive("backends")
        for key in ("driver", "placement", "seconds", "kernel", "connections", "sha256"):
            self.assertEqual(data[key], self.scale[key])
        self.assertEqual(data["stage"], "backends")
        matrix = groups(data)
        self.assertEqual(len(matrix), 16)
        pairs = list(comparisons(matrix, "backends"))
        self.assertEqual(len(pairs), 12)
        for size, a, b, result in pairs:
            self.assertEqual(b, ("ring64", 4))
            before = matrix[(size, *a)]
            after = matrix[(size, *b)]
            self.assertEqual(len(before), 8)
            self.assertEqual(len(after), 8)
            self.assertEqual(result["wins"], sum(y["rps"] > x["rps"] for x, y in zip(before, after)))
            self.assertEqual(result["core"], median(core_cost(y) / core_cost(x) for x, y in zip(before, after)))


class CompletionArchiveTests(unittest.TestCase):
    def test_plot_matches_validated_archive(self):
        self.assertEqual(render(Path("results/saturation")), Path("benchmarks/limits.svg").read_text())

    def test_matched_limit_and_engine_trials(self):
        reference = archive("backends")
        for stage in ("limits", "limits128", "completion"):
            with self.subTest(stage=stage):
                data = archive(stage)
                self.assertEqual(data["stage"], stage)
                for key in ("placement", "driver", "kernel", "seconds"):
                    self.assertEqual(data[key], reference[key])
                for name in ("bazel-bin/ws_ring", "build/load"):
                    self.assertEqual(data["sha256"][name], reference["sha256"][name])
                matrix = groups(data)
                self.assertEqual(len(data["rows"]), {"limits": 256, "limits128": 64, "completion": 48}[stage])
                for size, a, b, result in comparisons(matrix, stage):
                    self.assertEqual(a, ("ring64", 4))
                    before, after = matrix[(size, *a)], matrix[(size, *b)]
                    self.assertEqual(len(after), STAGES[stage])
                    self.assertEqual(result["rate"], median(y["rps"] / x["rps"] for x, y in zip(before, after)))
                    self.assertEqual(result["wins"], sum(y["rps"] > x["rps"] for x, y in zip(before, after)))

    def test_reject_incomplete_or_invalid_memory_probes(self):
        for damage in (lambda m: m.pop("ring64"),
                       lambda m: m["completion"].pop("assembling"),
                       lambda m: m["completion"].update(connections=32),
                       lambda m: m["ring64"]["start"].update(Rss=0),
                       lambda m: m["completion"]["completed"].update(Private_Dirty=-1)):
            with self.subTest(damage=damage), self.assertRaises(ValueError):
                data = archive("completion")
                damage(data["memory_kib"])
                groups(data)
