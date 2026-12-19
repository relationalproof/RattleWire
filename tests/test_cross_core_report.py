"""Validate cross-core placement evidence without requiring reserved hardware."""
import unittest

from benchmarks.cross_core_report import network_activity, validate_selection


class CrossCoreTests(unittest.TestCase):
    def setUp(self):
        self.plan = dict(cores=[[n, n+8] for n in range(8)], allowed=list(range(16)),
                         observer=0, exclude=[1, 2], active_targets=[10], worker=3, client=4,
                         reserved=[3, 4, 11, 12], interrupt_deltas={str(i): 0 for i in range(16)})
        self.plan["interrupt_deltas"]["10"] = 1000
        self.previous = dict(selected=[1, 2], siblings=[9, 10])
        self.current = dict(selected=[3, 4], siblings=[11, 12])

    def test_selection_is_reproducible_and_disjoint(self):
        validate_selection(self.plan, self.previous, self.current)
        for change in (dict(cores=[[0, 8]] + self.plan["cores"]), dict(worker=4, client=3),
                       dict(observer=11), dict(active_targets=[12]), dict(exclude=[]),
                       dict(allowed=list(range(12))), dict(reserved=[3, 4, 12])):
            with self.assertRaises(ValueError):
                validate_selection(dict(self.plan, **change), self.previous, self.current)
        with self.assertRaisesRegex(ValueError, "overlap"):
            validate_selection(self.plan, self.current, self.current)
        with self.assertRaisesRegex(ValueError, "topology"):
            validate_selection(self.plan, dict(self.previous, siblings=[]), self.current)

    def test_reject_partial_counts_and_interrupts_on_either_thread(self):
        counts = self.plan["interrupt_deltas"]
        for delta in ({}, {"10": -1}, {"3": 1}, {"12": 1}, {"4": False}):
            with self.assertRaises(ValueError):
                validate_selection(dict(self.plan, interrupt_deltas=counts | delta if delta else {}),
                                   self.previous, self.current)

    def test_reject_trace_on_wrong_cpu_or_outside_the_counter_audit(self):
        samples = [[10, 11, True, 0, 0], [20, 21, True, 1001, 2001]]
        for meta in [dict(cpu=10, observer=3), dict(cpu=7, observer=0)]:
            with self.assertRaisesRegex(ValueError, "observer"):
                network_activity(self.plan, meta, samples, [])
        with self.assertRaisesRegex(ValueError, "exceeds"):
            network_activity(self.plan, dict(cpu=10, observer=0), samples, [])
