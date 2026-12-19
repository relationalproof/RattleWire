import json
import unittest
from pathlib import Path

from benchmarks.hotspots import CASES, histogram


class HotspotTests(unittest.TestCase):
    def test_offsets_without_addresses(self):
        samples = ["  7fc321 wire_runtime::serve#abc+0x2f", " 7fc123 _sendto+0x2",
                   " ffff123 [unknown]", "7fff123 0x123456", " 7fc321 wire_runtime::serve#abc+0x2f"]
        self.assertEqual(histogram(samples), {"wire_runtime::serve#abc+0x2f": 2,
                                              "_sendto+0x2": 1, "[unknown]": 2})
        for broken in ([], samples[1:4], samples + ["PERF_RECORD_LOST 12"]):
            with self.assertRaises(ValueError):
                histogram(broken)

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
