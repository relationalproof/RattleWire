"""Test CPU-specific IRQ collection with synthetic procfs and sysfs counters."""
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks import irq_watch


class IrqWatchTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.vectors = self.root / "eth0/device/msi_irqs"
        self.vectors.mkdir(parents=True)
        (self.vectors / "36").touch()
        (self.root / "irq/36").mkdir(parents=True)
        self.mask = self.root / "irq/36/effective_affinity_list"
        self.mask.write_text("10\n")
        header = "      CPU0  CPU2  CPU10\n"
        (self.root / "interrupts").write_text(header + " 136: 5 6 7 other\n 36: 1 2 3 pci eth0\n")
        (self.root / "softirqs").write_text(header + " NET_TX: 2 3 4\n NET_RX: 5 6 8\n")

    def test_matches_exact_irq_and_cpu_label_across_offline_cpus(self):
        irq = irq_watch.vector("eth0", self.root)
        self.assertEqual(irq, 36)
        with patch("time.monotonic_ns", side_effect=[100, 101]):
            self.assertEqual(irq_watch.sample(10, irq, self.root), [100, 101, True, 3, 8])
        self.mask.write_text("2,10")
        self.assertFalse(irq_watch.sample(10, irq, self.root)[2])
        for cpu, name in [(1, 36), (10, 6)]:
            with self.assertRaises(ValueError):
                irq_watch.counter(self.root / "interrupts", name, cpu)

    def test_rejects_ambiguous_device_or_invalid_interface(self):
        (self.vectors / "37").touch()
        for name in ("eth0", "", "..", "./eth0", "/tmp"):
            with self.assertRaises(ValueError):
                irq_watch.vector(name, self.root)

    def test_observer_stays_off_target_and_omits_device_identifiers(self):
        topology = self.root / "cpu10/topology"
        topology.mkdir(parents=True)
        (topology / "thread_siblings_list").write_text("2,10")
        path = self.root / "trace.jsonl"
        with patch.object(irq_watch, "SYS", self.root), patch("os.sched_getaffinity", return_value={0, 2, 10}), \
                patch("os.sched_setaffinity") as pin, patch.object(irq_watch, "vector", return_value=36), \
                patch.object(irq_watch, "sample", return_value=[1, 2, True, 3, 4]), \
                patch("time.sleep", side_effect=KeyboardInterrupt):
            for bad in (2, 10, 7):
                with self.assertRaises(ValueError):
                    irq_watch.collect("eth0", 10, bad, path)
            with self.assertRaises(KeyboardInterrupt):
                irq_watch.collect("eth0", 10, 0, path)
        pin.assert_called_once_with(0, {0})
        meta, sample = map(json.loads, path.read_text().splitlines())
        self.assertEqual(meta, dict(cpu=10, observer=0, interval_ms=1000, counters=["nic_irq", "NET_RX"]))
        self.assertEqual(sample, [1, 2, True, 3, 4])
