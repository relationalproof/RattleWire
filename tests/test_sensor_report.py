"""Exercise sensor alignment without requiring hardware or wall-clock sleeps."""
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from benchmarks.sensor_report import association, paired_changes, read_trace, sensitivity, window


class SensorReportTests(unittest.TestCase):
    def test_trace_rejects_wrong_sources_overlap_and_partial_records(self):
        meta = dict(worker=1, client=2, observer=0, interval_ms=250,
                    frequency="cpuinfo_avg_freq", temperature="k10temp/Tctl")
        first = [1, 4, 4500000, 4600000, 87000]
        second = [5, 6, None, None, None]
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "trace.jsonl"

            def parse(*records):
                path.write_text("".join(json.dumps(r) + "\n" for r in records))
                return read_trace(path)

            self.assertEqual(parse(meta, first, second), (meta, [first, second]))
            for changed in (dict(frequency="scaling_cur_freq"), dict(temperature="Tdie"),
                            dict(observer=1), dict(interval_ms=500)):
                with self.assertRaises(ValueError):
                    parse(dict(meta, **changed), first)
            for bad in (first, [3, 6, 1, 2, 3], [7, 6, 1, 2, 3], [5, 6, 1, None, 3],
                        [5, 6, 0, 2, 3], [5, 6, 1, 2], [5, 6, True, 2, 3]):
                with self.assertRaises(ValueError):
                    parse(meta, first, bad)

    def test_intersection_excludes_setup_warmup_sorting_and_straddling_reads(self):
        row = dict(launch_ns=1_000_000_000, finish_ns=11_500_000_000)
        timed = [[t, t+1, 1, 2, 3] for t in range(1_500_000_000, 11_350_000_000, 250_000_000)]
        outside = [[1_499_999_999, 1_500_000_001, 1, 2, 3],
                   [11_349_999_999, 11_350_000_001, 1, 2, 3]]
        self.assertEqual(window(row, [outside[0], *timed, outside[1]]), timed)
        self.assertEqual(len(window(row, timed[1:])), len(timed) - 1)
        with self.assertRaisesRegex(ValueError, "interval"):
            window(dict(row, finish_ns=13_000_000_000), timed)
        for partial in ([], timed[3:], timed[:-4], timed[:13] + timed[15:]):
            with self.assertRaisesRegex(ValueError, "coverage"):
                window(row, partial)

    def test_sensitivity_exposes_an_influential_pair(self):
        self.assertEqual(sensitivity([1, 2, 3], [1, 3, 2]), "-1.00..+1.00")
        self.assertEqual(sensitivity([1, 2, 3, 4], [4, 3, 2, 1]), "-1.00..-1.00")
        self.assertEqual(sensitivity([1, 2, 3], [1, 2, 2]), "n/a")
        self.assertEqual(sensitivity([1, 2], [2, 1]), "n/a")

    def test_reversed_order_uses_frequency_ratios_and_temperature_differences(self):
        rows = [dict(trial=t, version=v, rps=r) for t, v, r in [
            (1, "before", 100), (1, "after", 150), (2, "after", 50), (2, "before", 100)]]
        a = [[0, 1, 4000000, 4000000, 85000]]
        b = [[0, 1, 3000000, 4000000, 86000], [2, 3, 5000000, 6000000, 87000]]
        changes = paired_changes(rows, [a, b, a, b])
        self.assertEqual(changes[0], [.5, 0, .25, 1.5])
        self.assertAlmostEqual(changes[1][2], -.2)
        self.assertEqual(changes[1][3], -1.5)
        self.assertEqual(association([1, 2], [2, 2]), "n/a")
        self.assertEqual(association([1, 2], [2, 1]), "-1.00")
