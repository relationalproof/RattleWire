"""Check archived measurements and detect broken comparisons."""
import json
import unittest
from pathlib import Path

from benchmarks.bench import CASES, summarize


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
