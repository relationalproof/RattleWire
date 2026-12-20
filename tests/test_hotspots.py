import json
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

from benchmarks.hotspots import CASES, LOW_BATCH, cpu_ticks, histogram, sample, summarize


class HotspotTests(unittest.TestCase):
    def test_worker_ticks_ignore_parentheses_and_child_time(self):
        self.assertEqual(cpu_ticks("17 (name ) with spaces) R 1 2 3 4 5 6 7 8 9 10 31 51 99 99"), (31, 51))

    @patch("benchmarks.hotspots.subprocess.check_output", return_value="7fc321 wire_runtime::serve#abc+0x2f")
    @patch("benchmarks.hotspots.run_pass")
    def test_zero_share_still_uses_the_mixed_generator(self, run, script):
        args = Namespace(low_batch=True)
        run.return_value = dict(count=123, warmup_count=3)
        row = sample(args, 4096, 2, 0)
        self.assertEqual(row["verified"], 126)
        self.assertEqual([c.args[2] for c in run.call_args_list], ["record", "stat", "time"])
        self.assertTrue(all(c.args[1] == ("ws_echo", 1, 4096, 2, 0) for c in run.call_args_list))
        run.reset_mock()
        args.low_batch = False
        self.assertNotIn("time", sample(args, 64, 1))
        run.assert_called_once()
        self.assertEqual(run.call_args.args[1], ("ws_echo", 1, 64, 1))

    def test_offsets_without_addresses(self):
        samples = ["  7fc321 wire_runtime::serve#abc+0x2f", " 7fc123 _sendto+0x2",
                   " ffff123 [unknown]", "7fff123 0x123456", " 7fc321 wire_runtime::serve#abc+0x2f"]
        self.assertEqual(histogram(samples), {"wire_runtime::serve#abc+0x2f": 2,
                                              "_sendto+0x2": 1, "[unknown]": 2})
        for broken in ([], samples[1:4], samples + ["PERF_RECORD_LOST 12"]):
            with self.assertRaises(ValueError):
                histogram(broken)

    def test_sparse_profile_uses_each_pass_own_verified_count(self):
        data = json.loads(Path("results/low-batch.json").read_text())
        self.assertEqual(data["placement"]["unisolated"], [])
        self.assertEqual(data["placement"]["mode"], "require")
        report = summarize(data)
        self.assertEqual(len(report), len(LOW_BATCH))
        for row, metrics in zip(data["rows"], report):
            timed, stat = row["time"], row["stat"]
            total = timed["count"] + timed["warmup_count"]
            self.assertEqual(metrics["cpu_ns"], timed["cpu_ns"] / total)
            self.assertEqual(metrics["wait_ns"], timed["runqueue_ns"] / total)
            self.assertAlmostEqual(metrics["busy_upper"], timed["cpu_ns"] / 1e9 / (timed["elapsed"] + .35))
            self.assertLess(abs(metrics["tick_cpu_ns"] / metrics["cpu_ns"] - 1), .005)
            self.assertEqual(metrics["system_share"], timed["system_ticks"] /
                             (timed["system_ticks"] + timed["user_ticks"]))
            for counter in ("cycles", "instructions"):
                self.assertEqual(metrics[counter], stat[counter] / (stat["count"] + stat["warmup_count"]))
            self.assertEqual(metrics["unknown_share"], row["offsets"]["[unknown]"] / row["samples"])

    def test_reject_damaged_profile(self):
        original = Path("results/low-batch.json").read_text()
        for field, bad in (("ticks_per_second", 0), ("seconds", 9), ("event", "cycles")):
            with self.subTest(field=field), self.assertRaises(ValueError):
                summarize({**json.loads(original), field: bad})
        for mode, field, bad in ((None, "percent", 0), (None, "samples", 2), (None, "verified", 2),
                                 ("record", "batch_percent", 25), ("stat", "instructions", 0),
                                 ("stat", "fragmented", True), ("time", "system_ticks", -1),
                                 ("time", "user_ticks", True), ("time", "count", 1)):
            with self.subTest(mode=mode, field=field), self.assertRaises(ValueError):
                data = json.loads(original)
                row = data["rows"][2]
                target = row if mode is None else row[mode]
                target[field] = bad
                summarize(data)

    def test_profile_matches_trace_and_reference_server(self):
        data = json.loads(Path("results/hotspots.json").read_text())
        trace = json.loads(Path("results/batching.json").read_text())
        baseline = json.loads(Path("results/cache-final2.json").read_text())
        self.assertEqual(data["sha256"]["ws_echo"], trace["sha256"]["ws_echo"])
        self.assertEqual(data["sha256"], baseline["sha256"]["after"])
        self.assertEqual([(row["size"], row["batch"]) for row in data["rows"]], CASES)
        for row in data["rows"]:
            self.assertEqual(row["samples"], sum(row["offsets"].values()))
            self.assertTrue(any(s.startswith("wire_runtime::serve#") for s in row["offsets"]))
            self.assertGreater(row["verified"], 0)
            self.assertEqual(row["verified"] % row["batch"], 0)
            self.assertGreater(row["samples"], row["offsets"].get("[unknown]", 0))
