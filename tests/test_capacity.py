"""Check the capacity comparison design and evidence without timing CI."""
import json
import unittest
from collections import Counter
from contextlib import redirect_stdout
from io import StringIO
from itertools import permutations
from pathlib import Path

from benchmarks.capacity import CASES, SIZES, compare, schedule
from benchmarks.layout import probe


class CapacityTests(unittest.TestCase):
    def test_every_workload_runs_each_order_once(self):
        rows = list(schedule())
        self.assertEqual(len(rows), 90)
        for case in CASES:
            orders = [tuple(n for t, c, n in rows if c == case and t == trial) for trial in range(1, 7)]
            self.assertCountEqual(orders, list(permutations(SIZES)))

    def test_debugger_accepts_only_numeric_frame_capacities(self):
        for capacity in (4103, -1, "8192", None):
            with self.assertRaises(ValueError):
                probe(None, capacity)

    def test_each_archived_trace_covers_the_checked_batches(self):
        data = json.loads(Path("results/capacity-probes.json").read_text())
        self.assertEqual(set(data["builds"]), set(map(str, SIZES)))
        batches = data["connections"] * data["rounds"]
        self.assertEqual(batches, 512)
        for capacity, build in data["builds"].items():
            self.assertEqual(build["input_mod4096"], {"88": 16, "2136": 16})
            self.assertEqual(len(build["memory_kib"]), 3)
            for run in build["memory_kib"]:
                self.assertEqual(run["connections"], 512)
                self.assertGreater(run["streaming"]["Rss"], run["upgraded"]["Rss"])
            traces = build["traces"]
            self.assertEqual([(r["size"], r["batch"]) for r in traces], [case[2:] for case in CASES])
            for row in traces:
                self.assertEqual(row["errors"], {})
                self.assertEqual(row["replies"], batches * row["batch"])
                replies = row["size"] + (2 if row["size"] < 126 else 4)
                request_bytes = (replies + 4) * row["batch"]
                first = min(int(capacity), request_bytes)
                reads = Counter({str(first): batches})
                if request_bytes > first:
                    reads[str(request_bytes - first)] += batches
                self.assertEqual(row["read_bytes"], reads)
                self.assertEqual(sum(reads.values()), row["calls"]["read"])
                self.assertEqual(row["calls"]["sendto"], row["calls"]["read"])
                self.assertEqual(sum(row["send_bytes"].values()), row["calls"]["sendto"])
                self.assertEqual(sum(int(k) * v for k, v in row["send_bytes"].items()), replies * row["replies"])
                self.assertEqual(sum(row["ready_events"].values()), row["calls"]["epoll_wait"])

    def test_timing_matches_traced_binaries_and_rejects_reordered_trials(self):
        evidence = json.loads(Path("results/capacity-probes.json").read_text())
        run = json.loads(Path("results/capacity-timing.json").read_text())
        self.assertEqual(evidence["sha256"], {str(n): run["sha256"][str(n)] for n in SIZES})
        repeat = json.loads(Path("results/capacity-repeat.json").read_text())
        for key in ("kernel", "connections", "seconds", "sha256", "cache", "perf"):
            self.assertEqual(run[key], repeat[key])
        self.assertTrue(run["cache"])
        self.assertTrue(set(run["isolation"]["selected"]).isdisjoint(repeat["isolation"]["selected"]))
        for data in (run, repeat):
            with redirect_stdout(StringIO()) as output:
                compare(data)
            self.assertEqual(output.getvalue().count("observed paired"), 3 * len(CASES))
        rows = run["rows"]
        rows[0], rows[1] = rows[1], rows[0]
        with self.assertRaisesRegex(ValueError, "schedule"):
            compare(run)
        rows[0], rows[1] = rows[1], rows[0]
        run["sha256"]["8256"] = run["sha256"]["8208"]
        with self.assertRaisesRegex(ValueError, "distinct"):
            compare(run)
