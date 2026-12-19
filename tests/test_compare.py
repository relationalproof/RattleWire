import json
import unittest
from pathlib import Path

from benchmarks.compare import summarize


class ProfileTests(unittest.TestCase):
    def setUp(self):
        self.case = ("ws_echo", 1, 64, 64)
        self.data = dict(rounds=1, cases=[self.case], perf=True, rows=[
            dict(case=self.case, version=version, trial=1, rps=128, count=128, elapsed=1,
                 batch=64, batches=2, warmup_count=64, cycles=384, instructions=960,
                 p50_us=3, p95_us=8, p99_us=10) for version in ("before", "after")
        ])

    def test_cpu_counters_include_warmup_but_rate_does_not(self):
        stats = summarize(self.data)[self.case, "after"]
        self.assertEqual(stats, dict(cycles=2, instructions=5, rps=128, p99_us=10, wins=0, ratio=1))

    def test_throughput_without_perf(self):
        self.data["perf"] = False
        self.data["rows"][1].update(elapsed=0.5, rps=256)
        self.data["rows"].reverse()
        stats = summarize(self.data)[self.case, "after"]
        self.assertEqual(stats, dict(rps=256, p99_us=10, wins=1, ratio=2))

    def test_incomplete_pair(self):
        self.data["rows"].pop()
        with self.assertRaisesRegex(ValueError, "incomplete"):
            summarize(self.data)

    def test_incomplete_warmup_batch(self):
        self.data["rows"][0]["warmup_count"] = 63
        with self.assertRaisesRegex(ValueError, "invalid measurement"):
            summarize(self.data)

    def test_archived_profiles(self):
        full = json.loads(Path("results/buffers.json").read_text())
        repeat = json.loads(Path("results/buffers-recheck.json").read_text())
        self.assertEqual(full["sha256"], repeat["sha256"])
        self.assertEqual(len(summarize(full)), 26)
        self.assertEqual(len(summarize(repeat)), 4)
        self.assertEqual(len(full["rows"]), 104)
        self.assertEqual(len(repeat["rows"]), 32)
