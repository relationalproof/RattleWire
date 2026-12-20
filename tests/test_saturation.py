import json
import struct
import unittest
from collections import Counter
from itertools import permutations

from benchmarks.saturation import SIZES, merge, schedule, validate_row


class SaturationTests(unittest.TestCase):
    def test_order_balances_position_and_previous_option(self):
        for stage in ("scale", "backends"):
            for size in SIZES:
                series = [(backend, width) for trial, n, backend, width in schedule(stage) if n == size]
                self.assertEqual(len(series), 16 if stage == "scale" else 32)
                for i in range(0, len(series), 16):
                    rows = [series[j:j+4] for j in range(i, i+16, 4)]
                    options = set(series)
                    for column in zip(*rows):
                        self.assertEqual(set(column), options)
                    pairs = Counter(pair for row in rows for pair in zip(row, row[1:]))
                    self.assertEqual(pairs, Counter(permutations(options, 2)))

    def test_impossible_cpu_or_client_window(self):
        row = dict(batch=1, fragmented=False, count=100, batches=100, elapsed=2, rps=50,
                   p50_us=1, p95_us=2, p99_us=3, gomaxprocs=2, width=2, warmup_count=5,
                   cpu_ns=2_000_000_000, runqueue_ns=1, client_cpu_ns=3_000_000_000)
        validate_row(row)
        for key, value in (("gomaxprocs", 1), ("runqueue_ns", -1), ("client_cpu_ns", 5_000_000_000),
                           ("cpu_ns", 3_000_000_000), ("count", 10), ("fragmented", True)):
            with self.subTest(key=key), self.assertRaises(ValueError):
                validate_row({**row, key: value})

    def test_merge_pools_raw_latencies_across_unequal_shards(self):
        def output(n, us):
            shard = dict(batch=1, fragmented=False, count=n, batches=n, elapsed=2, rps=n/2,
                         p50_us=us, p95_us=us, p99_us=us, gomaxprocs=1, warmup_count=5,
                         cpu_ns=100, runqueue_ns=0, client_cpu_ns=1200)
            return json.dumps(shard).encode() + b"\n" + struct.pack("<q", us * 1000) * n

        outputs = [output(99, 10), output(1, 80)]
        row = merge(outputs, 2_350_000_000)
        self.assertEqual((row["p99_us"], row["count"], row["rps"]), (10, 100, 50))
        self.assertEqual((row["warmup_count"], row["client_cpu_ns"]), (10, 2400))
        for damaged in (outputs[0][:-1], outputs[0][:-8] + struct.pack("<q", 2000) * 2,
                        outputs[1][:-8] + struct.pack("<q", 1)):
            with self.assertRaises(ValueError):
                merge([damaged], 2_350_000_000)
