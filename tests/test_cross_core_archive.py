"""Replay two complete runs with different worker and client cores."""
import json
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path

from benchmarks import cross_core_report, sensor_report

REFERENCE = Path("results/options-2core-irq")
REPEAT = Path("results/options-2core-cross")


class CrossCoreArchiveTests(unittest.TestCase):
    def test_cross_core_replay_and_external_irq_peak(self):
        with redirect_stdout(StringIO()) as out:
            cross_core_report.report(REFERENCE, REPEAT)
        log = out.getvalue()
        self.assertIn("Reserved CPUs [3, 4, 11, 12] recorded zero network device IRQs", log)
        self.assertIn("Largest NIC IRQ count between polls 25651", log)
        self.assertIn("Enclosing trial 2 before 64 118 CPU 11 busy 0.10% CPU 12 busy 0.00%", log)
        self.assertEqual(log.count("relative MAD"), 10)
        for gain in ("+25.912%", "+24.805%", "-0.003%"):
            self.assertIn(f"CPUs [3, 4] paired {gain}", log)

    def test_each_coalescing_batch_won_every_pair_on_both_placements(self):
        for root in (REFERENCE, REPEAT):
            data = json.loads((root / "batches-comparison.json").read_text())
            for case in ([4096, 2], [1024, 8]):
                rates = {(r["trial"], r["version"]): r["rps"]
                         for r in data["rows"] if r["case"][2:] == case}
                for trial in range(1, 7):
                    self.assertGreater(rates[trial, "after"], rates[trial, "before"])

    def test_cpu_sets_restored_and_sensors_cover_all_trials(self):
        states = json.loads((REPEAT / "partition.json").read_text())
        self.assertEqual(states["before"], states["restored"])
        self.assertEqual(states["start"], states["end"])
        self.assertEqual(states["start"]["cpuset.cpus.isolated"], "3-4,11-12")
        self.assertEqual(states["before"]["cpuset.cpus.isolated"], "")
        for scope in ("", "user.slice/", "system.slice/"):
            self.assertEqual(states["before"][scope + "cpuset.cpus.effective"], "0-15")
            self.assertEqual(states["start"][scope + "cpuset.cpus.effective"], "0-2,5-10,13-15")
        meta, samples = sensor_report.read_trace(REPEAT / "sensors.jsonl")
        rows = []
        for path in REPEAT.glob("*-*.json"):
            stage = json.loads(path.read_text())
            with redirect_stdout(StringIO()):
                sensor_report.report(stage, meta, samples)
            rows.extend(stage["rows"])
        self.assertEqual(len(rows), 120)
        self.assertLess(max(row["sibling_busy"] for row in rows), .002)
