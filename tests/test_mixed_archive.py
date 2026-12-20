"""Validate the full mixed-traffic sweep and its independent host diagnostics."""
import json
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

from benchmarks import cross_core_report, irq_report, mixed, sensor_report

ROOT = Path("results/options-mixed")


def read(name):
    return json.loads((ROOT / name).read_text())


class MixedArchiveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with redirect_stdout(StringIO()):
            cls.results = mixed.run(ROOT, quiet=True)
        cls.rows = [r for data in cls.results.values() for r in data["rows"]]

    def test_new_client_same_server_and_all_trial_shares(self):
        old = json.loads(Path("results/options-2core-cross/hashes.json").read_text())
        self.assertEqual(read("hashes.json")["ws_echo"], old["ws_echo"])
        self.assertNotEqual(read("hashes.json")["load"], old["load"])
        self.assertEqual(len(self.rows), 288)
        for row in self.rows:
            share = 100 * row["batch"] * row["batches"] / row["count"]
            self.assertLess(abs(share - row["batch_percent"]), .003)

    def test_sustained_benefit_and_adjacent_lower_points(self):
        for size, lower, first in ((4096, 25, 50), (1024, 50, 75)):
            points = {p: mixed.finding(self.results[size, p, "comparison"]) for p in mixed.SHARES}
            self.assertEqual(mixed.threshold(points), first)
            self.assertLess(points[lower].rate, 1.05)
            self.assertEqual(points[lower].wins, 6)
            self.assertLess(points[first].cpu, 1)
            self.assertLess(points[first].single_p99, 1)
            self.assertLess(points[first].batch_p99, 1)
            self.assertIsNone(points[0].batch_p99)
            self.assertIsNone(points[100].single_p99)

    def test_placement_interrupts_sensor_coverage_and_cleanup(self):
        old = json.loads(Path("results/options-2core-irq/single-control.json").read_text())
        current = self.results[4096, 0, "control"]
        plan = read("selection.json")
        cross_core_report.validate_selection(plan, old["isolation"], current["isolation"])
        meta, records = irq_report.read_trace(ROOT / "irq.jsonl")
        with redirect_stdout(StringIO()):
            cross_core_report.network_activity(plan, meta, records, self.rows)
        sensors, samples = sensor_report.read_trace(ROOT / "sensors.jsonl")
        self.assertEqual([sensors["worker"], sensors["client"]], current["isolation"]["selected"])
        for row in self.rows:
            self.assertTrue(sensor_report.window(row, samples))
        self.assertEqual(read("partition.json"),
                         json.loads(Path("results/options-2core-cross/partition.json").read_text()))
