"""Check off-core sampling with a synthetic sysfs tree."""
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks import sensors


class SensorTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.output = self.root / "samples.jsonl"
        for cpu in (1, 2):
            base = self.root / f"cpu{cpu}"
            (base / "topology").mkdir(parents=True)
            (base / "topology/thread_siblings_list").write_text(f"{cpu},{cpu+8}\n")
            (base / "cpufreq").mkdir()
            (base / "cpufreq/cpuinfo_avg_freq").write_text(str(4000000 + cpu))
        self.chip = self.root / "hwmon3"
        self.chip.mkdir()
        (self.chip / "name").write_text("k10temp\n")
        (self.chip / "temp2_label").write_text("Tdie\n")
        (self.chip / "temp1_label").write_text("Tctl\n")
        (self.chip / "temp1_input").write_text("75250\n")
        sysfs = patch.object(sensors, "SYS", self.root)
        sysfs.start()
        self.addCleanup(sysfs.stop)

    def test_sample_records_both_read_bounds_in_cpu_order(self):
        files = sensors.sensor_files(1, 2, self.root)
        with patch.object(sensors, "sensor_files", return_value=files), \
                patch("os.sched_getaffinity", return_value={0, 3}), \
                patch("os.sched_setaffinity") as pin, \
                patch("time.monotonic_ns", side_effect=[100, 120]), \
                patch("time.sleep", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            sensors.collect(1, 2, 0, self.output)
        pin.assert_called_once_with(0, {0})
        meta, sample = map(json.loads, self.output.read_text().splitlines())
        self.assertEqual(meta["interval_ms"], 250)
        self.assertEqual(meta["observer"], 0)
        self.assertEqual(sample, [100, 120, 4000001, 4000002, 75250])

    def test_rejects_shared_core_or_disallowed_observer(self):
        with patch("os.sched_setaffinity") as pin, patch("os.sched_getaffinity", return_value={0}):
            for cpu in [1, 2, 9, 10, 3]:
                with self.assertRaises(ValueError):
                    sensors.collect(1, 2, cpu, self.output)
            with self.assertRaises(ValueError):
                sensors.collect(1, 1, 0, self.output)
            pin.assert_not_called()

    def test_sensor_must_be_unambiguous(self):
        (self.chip / "temp2_label").write_text("Tctl")
        with self.assertRaises(ValueError):
            sensors.sensor_files(1, 2, self.root)
        (self.chip / "name").write_text("nvme")
        with self.assertRaises(ValueError):
            sensors.sensor_files(1, 2, self.root)
