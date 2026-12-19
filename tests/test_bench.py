"""Check archived measurements and detect broken comparisons."""
import json
import tempfile
import unittest
from pathlib import Path

from benchmarks.bench import CASES, summarize
from benchmarks.metrics import binary_hashes, check_binaries


class ComparisonTests(unittest.TestCase):
    def setUp(self):
        self.data = json.loads(Path("results/confirm.json").read_text())

    def test_recorded_workloads(self):
        matrix = json.loads(Path("results/bench.json").read_text())
        matrix["cases"] = CASES
        self.assertEqual(len(summarize(matrix)), 16)

    def test_pair_by_trial_even_if_rows_are_reordered(self):
        self.data["rows"].reverse()
        rows = {r["backend"]: r for r in summarize(self.data)}
        self.assertEqual(rows["ring64"]["wins"], 5)
        self.assertAlmostEqual(rows["ring64"]["ratio"], 1.010437, places=6)
        self.assertAlmostEqual(rows["rattle"]["p99_us"], 166.61, places=2)

    def test_missing_or_duplicated_trial(self):
        row = self.data["rows"].pop()
        with self.assertRaisesRegex(ValueError, "incomplete"):
            summarize(self.data)
        self.data["rows"].extend([row, row])
        with self.assertRaisesRegex(ValueError, "duplicate"):
            summarize(self.data)

    def test_missing_workload(self):
        self.data["cases"] = CASES
        with self.assertRaisesRegex(ValueError, "workloads"):
            summarize(self.data)

    def test_corrupted_sample(self):
        for key, value in [("p95_us", 0), ("p99_us", float("inf")), ("rps", 1),
                           ("elapsed", 0), ("count", 0), ("batch", 64)]:
            with self.subTest(key=key):
                sample = dict(self.data["rows"][0], **{key: value})
                with self.assertRaisesRegex(ValueError, "inconsistent"):
                    summarize(dict(self.data, rows=[sample]))

    def test_cpu_times_require_all_backends_and_valid_counters(self):
        for row in self.data["rows"]:
            row.update(warmup_count=1, cpu_ns=(row["count"] + 1) * 2000, runqueue_ns=0)
        for stats in summarize(self.data):
            self.assertEqual(stats["cpu_ns"], 2000)
            self.assertEqual(stats["runqueue_ns"], 0)
        for k, v in (("cpu_ns", 0), ("runqueue_ns", -1), ("warmup_count", float("nan"))):
            row = self.data["rows"][0]
            old, row[k] = row[k], v
            with self.assertRaisesRegex(ValueError, "CPU"):
                summarize(self.data)
            row[k] = old
        for row in self.data["rows"]:
            if row["backend"] == "epoll":
                del row["cpu_ns"], row["runqueue_ns"]
        with self.assertRaisesRegex(ValueError, "CPU"):
            summarize(self.data)

    def test_binaries_must_remain_unchanged(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "load"
            path.write_bytes(b"before")
            paths = {"client": path}
            hashes = binary_hashes(paths)
            check_binaries(paths, hashes)
            path.write_bytes(b"after")
            with self.assertRaisesRegex(RuntimeError, "changed"):
                check_binaries(paths, hashes)

    def test_runtime_matrix_has_memory_and_cpu_for_every_backend(self):
        matrix = json.loads(Path("results/v03-bench.json").read_text())
        clients = json.loads(Path("results/v03-clients.json").read_text())
        rows = summarize(matrix)
        self.assertEqual(len(rows), 16)
        self.assertEqual(len(matrix["rows"]), 64)
        self.assertEqual(matrix["sha256"]["build/load"], clients["sha256"]["before"]["load"])
        for row in rows:
            self.assertGreater(row["cpu_ns"], 0)
            snapshot = matrix["memory_kib"][row["backend"]]
            self.assertEqual(snapshot["connections"], 512)
            self.assertGreater(snapshot["after_batch"]["Rss"], 0)

    def test_streaming_memory_and_throughput_use_same_servers(self):
        memory = json.loads(Path("results/stream-memory.json").read_text())
        rates = json.loads(Path("results/stream-64k.json").read_text())
        control = json.loads(Path("results/stream-direct.json").read_text())
        self.assertEqual(rates["cases"], [[65536, 32]])
        self.assertEqual(len(rates["rows"]), 16)
        self.assertEqual(len(summarize(rates)), 4)
        for binary in ("ws_echo", "ws_ring"):
            digest = memory["sha256"][binary]
            self.assertEqual(rates["sha256"][f"bazel-bin/{binary}"], digest)
            self.assertEqual(control["sha256"]["after"][binary], digest)
        self.assertEqual(set(memory["memory_kib"]), {"native", "epoll", "uring"})
        for run in memory["memory_kib"].values():
            self.assertEqual(run["connections"], 512)
            for stage in ("upgraded", "after_batch", "assembling", "streaming", "completed"):
                self.assertGreaterEqual(run[stage]["Rss"], run[stage]["Private_Dirty"])
                self.assertGreater(run[stage]["Private_Dirty"], 0)
