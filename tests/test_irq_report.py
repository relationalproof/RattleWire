"""Check monotonic counter differences and same-host IRQ alignment."""
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from benchmarks.irq_report import rates, read_trace, tick_summary


class IrqReportTests(unittest.TestCase):
    def test_rejects_missing_or_invalid_samples_and_counter_resets(self):
        meta = dict(cpu=10, observer=0, interval_ms=1000, counters=["nic_irq", "NET_RX"])
        first = [1, 3, True, 100, 200]
        second = [4, 6, True, 200, 300]
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "irq.jsonl"

            def parse(*records):
                path.write_text("".join(json.dumps(r) + "\n" for r in records))
                return read_trace(path)

            self.assertEqual(parse(meta, first, second), (meta, [first, second]))
            for bad in (None, dict(meta, cpu=0), dict(meta, counters=["NET_RX", "nic_irq"])):
                with self.assertRaises(ValueError):
                    parse(bad, first, second)
            for bad in ([2, 6, True, 200, 300], [4, 5, True, 99, 300], [4, 5, True, 101, 199],
                        [4, 5, 1, 200, 300], [4, 5, True, None, 300], first, []):
                with self.assertRaises(ValueError):
                    parse(meta, first, bad)
            with self.assertRaises(ValueError):
                parse(meta, first)

    def test_totals_reject_double_counting_an_interval(self):
        ticks = dict(user=1, nice=0, system=0, irq=2, softirq=3, steal=0, rest=994)
        a = dict(launch_ns=1, finish_ns=10_500_000_000, elapsed=10, sibling_ticks={"10": ticks})
        b = dict(a, launch_ns=11_000_000_000, finish_ns=21_500_000_000)
        self.assertEqual(tick_summary([b, a], 10),
                         dict(user=2, nice=0, system=0, irq=4, softirq=6, steal=0))
        with self.assertRaisesRegex(ValueError, "client interval"):
            tick_summary([a, a], 10)

    def test_rates_use_only_consecutive_complete_reads_inside_client_lifetime(self):
        ns = 1_000_000_000
        trial = dict(launch_ns=ns, finish_ns=11*ns + ns//2)
        samples = [[i*ns, i*ns + 100, True, 1000 + 100*i, 200*i] for i in range(1, 12)]
        before = [ns-1, ns+1, False, 0, 0]
        after = [11*ns+ns//2-1, 12*ns, False, 9999, 99999]
        self.assertEqual(rates(trial, [before, *samples, after]), (100, 200))
        for bad in ([], samples[:1], samples[2:], samples[:-2], samples[:3]+samples[4:]):
            with self.assertRaisesRegex(ValueError, "coverage"):
                rates(trial, bad)
        samples[4][2] = False
        with self.assertRaisesRegex(ValueError, "target"):
            rates(trial, samples)
