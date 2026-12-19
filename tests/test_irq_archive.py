"""Replay the isolated capacity run with per-state sibling and network counters."""
import json
import unittest
from unittest.mock import patch
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

from benchmarks import irq_report, sensor_report
from benchmarks.confirm_capacity import PHASES, confirm
from benchmarks.isolation import paired_stats

ROOT = Path("results/options-2core-irq")


def read(name):
    return json.loads((ROOT / name).read_text())


class IrqArchiveTests(unittest.TestCase):
    def test_same_binaries_and_partition_restoration(self):
        old = Path("results/options-2core-10s")
        for name in ("hashes.json", "partition.json"):
            self.assertEqual(read(name), json.loads((old / name).read_text()))
        self.assertEqual(read("single-control.json")["isolation"],
                         json.loads((old / "single-control.json").read_text())["isolation"])

    def test_diagnostic_coverage_and_activity_across_stages(self):
        meta, records = irq_report.read_trace(ROOT / "irq.jsonl")
        sensors, samples = sensor_report.read_trace(ROOT / "sensors.jsonl")
        self.assertEqual((meta["cpu"], meta["observer"]), (10, 0))
        self.assertTrue(all(record[2] for record in records))
        rows = []
        for name, _ in PHASES:
            for kind in ("control", "comparison"):
                data = read(f"{name}-{kind}.json")
                with redirect_stdout(StringIO()):
                    irq_report.report(data, meta, records)
                    sensor_report.report(data, sensors, samples)
                rows.extend(data["rows"])
        self.assertEqual(len(rows), 120)
        self.assertEqual(irq_report.tick_summary(rows, 10),
                         dict(user=0, nice=0, system=0, irq=51, softirq=188, steal=0))

    def test_rejects_mismatched_sibling_or_missing_breakdown(self):
        meta, records = irq_report.read_trace(ROOT / "irq.jsonl")
        data = read("single-control.json")
        for bad in (dict(meta, cpu=2), dict(meta, observer=1), dict(meta, observer=9)):
            with self.assertRaisesRegex(ValueError, "sibling ticks"):
                irq_report.report(data, bad, records)
        for row in data["rows"]:
            del row["sibling_ticks"]
        with self.assertRaisesRegex(ValueError, "sibling ticks"):
            irq_report.report(data, meta, records)

    def test_replay_all_ten_checks_and_the_two_batch_gains(self):
        with redirect_stdout(StringIO()) as out:
            confirm(ROOT, long_run=True)
        self.assertEqual(out.getvalue().count(" pass paired"), 10)
        self.assertIn("All four stages passed", out.getvalue())
        rows = read("batches-comparison.json")["rows"]
        for case, ratio in (([4096, 2], 1.2513), ([1024, 8], 1.2505)):
            stats = paired_stats([r for r in rows if r["case"][2:] == case], 6)
            self.assertAlmostEqual(stats.center, ratio, places=4)
            self.assertEqual(stats.slower, 0)

    def test_irq_report_reproduces_the_peak_and_associations(self):
        paths = sorted(ROOT.glob("*-*.json"))
        args = ["irq_report", str(ROOT / "irq.jsonl"), *map(str, paths)]
        with patch("sys.argv", args), redirect_stdout(StringIO()) as out:
            irq_report.main()
        self.assertIn("busy 1.93%, NIC IRQ/s 448.6, NET_RX/s 5423.8", out.getvalue())
        self.assertIn("NET_RX/s median 84.7, busy correlation +0.97", out.getvalue())
        self.assertIn("leave-one-trial-out range +0.96..+0.98", out.getvalue())
