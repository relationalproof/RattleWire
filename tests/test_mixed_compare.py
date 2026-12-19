"""Verify the mixed message accounting and class-specific latency fields."""
import unittest
from contextlib import redirect_stderr
from io import StringIO
from unittest.mock import patch

from benchmarks.compare import main, summarize, valid_measurement


class MixedSampleTests(unittest.TestCase):
    def setUp(self):
        self.case = ["ws_echo", 1, 1024, 8, 25]
        self.row = dict(batch=8, batches=125, singles=3000, count=4000, elapsed=2, rps=2000,
                        batch_percent=25, warmup_count=39, p50_us=50, p95_us=80, p99_us=90,
                        single_p99_us=85, batch_p99_us=180, fragmented=False)

    def test_logical_share_and_class_latencies(self):
        self.assertTrue(valid_measurement(self.row, self.case, 1))
        data = dict(connections=1, rounds=1, cases=[self.case], perf=False, rows=[
            dict(self.row, version=v, case=self.case, trial=1) for v in ("before", "after")])
        result = summarize(data)[tuple(self.case), "after"]
        self.assertEqual(result["batch_p99_us"], 180)
        self.assertEqual(result["single_p99_us"], 85)
        self.assertEqual(result["rps"], 2000)

    def test_rejects_bad_counts_missing_classes_and_unmarked_mixture(self):
        for change in (dict(count=3999), dict(batch_percent=50), dict(batches=124, singles=3008),
                       dict(batch_p99_us=0), dict(single_p99_us=None), dict(batch_p99_us=float("nan")),
                       dict(singles=-1), dict(fragmented=True), dict(warmup_count=-1)):
            self.assertFalse(valid_measurement(dict(self.row, **change), self.case, 1), change)
        self.assertFalse(valid_measurement(self.row, self.case[:4], 1))
        self.assertFalse(valid_measurement(self.row, self.case, None))

    def test_pure_endpoints_require_zero_for_absent_class(self):
        for percent, counts in [(0, dict(singles=4000, batches=0, batch_p99_us=0, single_p99_us=90)),
                                (100, dict(singles=0, batches=500, single_p99_us=0, batch_p99_us=90))]:
            case = self.case[:4] + [percent]
            row = dict(self.row, **counts, batch_percent=percent)
            self.assertTrue(valid_measurement(row, case, 32))
            self.assertFalse(valid_measurement(dict(row, p99_us=91), case, 32))

    def test_cli_rejects_invalid_sweeps_before_launch(self):
        base = ["compare.py", "--receive-capacities", "8192", "8256", "--isolation", "observe"]
        for tail in (["--batch-percent", "20"], ["--case", "0", "2", "--batch-percent", "0"],
                     ["--case", "4096", "1", "--batch-percent", "20"],
                     ["--case", "1024", "8", "--batch-percent", "20", "20"],
                     ["--case", "1024", "8", "--batch-percent", "101"],
                     ["--case", "1024", "8", "--batch-percent", "25", "--fragment-both"]):
            with patch("sys.argv", base + tail), redirect_stderr(StringIO()), self.assertRaises(SystemExit) as exc:
                main()
            self.assertEqual(exc.exception.code, 2)
