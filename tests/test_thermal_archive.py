"""Replay the isolated ten-second measurements offline."""
import json
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

from benchmarks.confirm_capacity import PHASES, confirm
from benchmarks.isolation import paired_stats
from benchmarks.sensor_report import read_trace, report, window

ROOT = Path("results/options-2core-10s")


def read(name):
    return json.loads((ROOT / name).read_text())


class LongPilotTests(unittest.TestCase):
    def test_previous_binaries_and_full_cpu_restoration(self):
        old = Path("results/options-2core-isolated")
        self.assertEqual(read("hashes.json"), json.loads((old / "hashes.json").read_text()))
        self.assertEqual(read("partition.json"), json.loads((old / "partition.json").read_text()))
        with redirect_stdout(StringIO()), self.assertRaisesRegex(ValueError, "configuration"):
            confirm(ROOT)

    def test_sensor_alignment_for_every_archived_trial(self):
        meta, samples = read_trace(ROOT / "sensors.jsonl")
        totals = []
        for name, _ in PHASES:
            for kind in ("control", "comparison"):
                data = read(f"{name}-{kind}.json")
                with redirect_stdout(StringIO()) as out:
                    report(data, meta, samples)
                self.assertEqual(out.getvalue().count("paired rate correlation"), len(data["cases"]))
                totals.append(sum(len(window(r, samples)) for r in data["rows"]))
        self.assertEqual(totals, [477, 477, 1910, 1911])

    def test_sensor_report_requires_matching_cores_and_source(self):
        meta, samples = read_trace(ROOT / "sensors.jsonl")
        data = read("single-control.json")
        for change in (dict(observer=9), dict(worker=2, client=1), dict(client=3)):
            with self.assertRaisesRegex(ValueError, "placement"):
                report(data, dict(meta, **change), samples)
        with self.assertRaisesRegex(ValueError, "coverage"):
            report(data, meta, samples[100:])
        with redirect_stdout(StringIO()) as out:
            report(data, meta, samples)
        self.assertIn("worker +0.88, client +0.86, Tctl -0.92", out.getvalue())
        stats = paired_stats(data["rows"], 6)
        self.assertTrue(stats.stable_control())
        self.assertAlmostEqual(stats.scatter, .0035, places=4)

    def test_final_stage_stops_only_on_three_consecutive_sibling_spikes(self):
        with redirect_stdout(StringIO()) as out, self.assertRaises(SystemExit) as result:
            confirm(ROOT, long_run=True)
        self.assertEqual(result.exception.code, 3)
        self.assertEqual(out.getvalue().count(" inconclusive paired"), 2)
        self.assertEqual(out.getvalue().count(" pass paired"), 8)
        data = read("batches-comparison.json")
        self.assertEqual([(index, cpu) for index, row in enumerate(data["rows"])
                          for cpu, value in row["sibling_activity"].items() if value > .05],
                         [(18, "10"), (19, "10"), (20, "10")])
        for case in data["cases"]:
            rows = [r for r in data["rows"] if r["case"] == case]
            stats = paired_stats(rows, 6)
            self.assertFalse(stats._replace(busy=.05).noisy())
            self.assertGreater(stats.center, .95)
            if case[2:] == [4096, 2]:
                self.assertAlmostEqual(stats.center, 1.2535, places=4)
                self.assertFalse(stats.noisy())
