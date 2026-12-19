"""Exercise core selection and IRQ accounting on a synthetic Linux host."""
import json
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks import select_cores as selector


class SelectionTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cores = [[i, i+6] for i in range(6)]
        (self.root / "online").write_text("0-11")
        for group in self.cores:
            for cpu in group:
                base = self.root / f"cpu{cpu}/topology"
                base.mkdir(parents=True)
                (base / "thread_siblings_list").write_text(",".join(map(str, group)))
        for name, state, vectors in [("eth", "up", [(20, "7"), (21, "2,8")]),
                                     ("wifi", "down", [(22, "0-11")])]:
            base = self.root / name
            msi = base / "device/msi_irqs"
            msi.mkdir(parents=True)
            (base / "operstate").write_text(state)
            for irq, target in vectors:
                (msi / str(irq)).touch()
                path = self.root / f"irq/{irq}"
                path.mkdir(parents=True)
                (path / "effective_affinity_list").write_text(target)
        (self.root / "interrupts").write_text("CPU0 CPU2 CPU7\n20: 10 20 30 eth\n"
                                              "21: 0 11 0 eth\n22: 0 0 0 wifi\nNMI: 1 2 3\n")

    def test_select_whole_cores_away_from_all_active_targets(self):
        snapshot = selector.network(self.root, self.root)
        with patch.object(selector, "SYS", self.root), patch("os.sched_getaffinity", return_value=set(range(12))):
            plan = selector.select(snapshot, 0, {9})
            self.assertEqual(plan["cores"], self.cores)
            self.assertEqual(plan["active_targets"], [2, 7, 8])
            self.assertEqual(plan["down_vectors"], 1)
            self.assertEqual(plan["reserved"], [4, 5, 10, 11])
            self.assertEqual((plan["worker"], plan["client"]), (4, 5))
            with self.assertRaisesRegex(ValueError, "observer"):
                selector.select(snapshot, 15, set())
            (self.root / "cpu6/topology/thread_siblings_list").write_text("6")
            with self.assertRaisesRegex(ValueError, "topology"):
                selector.topology()

    def test_incomplete_or_insufficient_cores_are_ineligible(self):
        with self.assertRaisesRegex(ValueError, "complete cores"):
            selector.choose(self.cores, set(range(11)), 0, {1, 2}, {9})
        with self.assertRaisesRegex(ValueError, "complete cores"):
            selector.choose(self.cores, set(range(12)), 0, {1, 2}, {9, 10})

    def test_audit_includes_down_interface_and_rejects_affinity_drift(self):
        before = selector.network(self.root, self.root)
        (self.root / "interrupts").write_text("CPU0 CPU2 CPU7\n20: 10 20 40\n21: 0 13 0\n22: 3 0 0\n")
        after = selector.network(self.root, self.root)
        self.assertEqual(selector.audit(before, after), {"0": 3, "2": 2, "7": 10})
        with self.assertRaisesRegex(ValueError, "decreased"):
            selector.audit(after, before)
        for bad in ({}, dict(after, extra=None)):
            with self.assertRaisesRegex(ValueError, "vectors"):
                selector.audit(before, bad)
        for key, val in (("irq/21/effective_affinity_list", "1"), ("wifi/operstate", "up")):
            original = (self.root / key).read_text()
            (self.root / key).write_text(val)
            with self.assertRaisesRegex(ValueError, "changed"):
                selector.audit(before, selector.network(self.root, self.root))
            (self.root / key).write_text(original)

    def test_cli_audit_pins_observer_and_preserves_previous_results(self):
        path = self.root / "selection.json"
        snapshot = selector.network(self.root, self.root)
        args = ["select_cores", "--observer", "0", "--exclude", "3,9", "--audit", str(path)]
        with patch.object(selector, "SYS", self.root), patch.object(selector, "network", return_value=snapshot), \
                patch("os.sched_getaffinity", return_value=set(range(12))), patch("sys.argv", args), \
                patch("signal.pause", side_effect=KeyboardInterrupt), patch("os.sched_setaffinity") as pin, \
                redirect_stdout(StringIO()):
            selector.main()
            pin.assert_called_once_with(0, {0})
            with self.assertRaises(FileExistsError):
                selector.main()
        result = json.loads(path.read_text())
        self.assertEqual(result["interrupt_deltas"], {"0": 0, "2": 0, "7": 0})
        self.assertEqual(result["reserved"], [4, 5, 10, 11])

    def test_legacy_irq_and_missing_vector(self):
        msi = self.root / "wifi/device/msi_irqs"
        (msi / "22").unlink()
        msi.rmdir()
        (msi.parent / "irq").write_text("22")
        self.assertIn(22, selector.network(self.root, self.root))
        (msi.parent / "irq").write_text("23")
        with self.assertRaisesRegex(ValueError, "missing network vector"):
            selector.network(self.root, self.root)
