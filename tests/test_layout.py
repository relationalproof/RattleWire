"""Keep the address probe separate from the timed socket runs."""
import csv
import json
import unittest
from pathlib import Path

from benchmarks.compare import summarize
from benchmarks.layout import offsets


class LayoutTests(unittest.TestCase):
    def test_frame_starts_come_from_the_last_read_per_peer(self):
        log = ("input 4 20\ninput 4 584\ninput 9 600\nreply 9 604\n"
               "reply 4 588\ninput 10 4092\nreply 10 0\n")
        self.assertEqual(offsets(log, 3), {584: 1, 600: 1, 4092: 1})

    def test_incomplete_duplicate_or_unrelated_reply(self):
        for output in ("input 4 584", "reply 4 588", "input 4 584\nreply 5 588",
                       "input 4 584\nreply 4 589", "input 4 584\nreply 4 588\nreply 4 588",
                       "input 4 4096\nreply 4 4"):
            with self.subTest(output=output), self.assertRaises(ValueError):
                offsets(output, 1)

    def test_alignment_sweep(self):
        for cpu in (2, 10):
            with Path(f"results/alignment-{cpu}.csv").open() as data:
                rows = list(csv.DictReader(data))
            self.assertEqual(len(rows), 48)
            positions = [584, 600, 2632, 2648]
            for i, row in enumerate(rows):
                offset = positions[(i // 4 + i % 4) % 4]
                self.assertEqual(int(row["input_mod4096"]), offset)
                self.assertEqual(int(row["payload_mod32"]), (offset + 8) % 32)
                self.assertEqual(int(row["count"]), 1_000_000)
                self.assertGreater(int(row["cpu_ns"]), 0)
                self.assertGreater(int(row["elapsed_ns"]), 0)

    def test_socket_reports_match_the_probed_executables(self):
        layouts = json.loads(Path("results/cache-layout.json").read_text())
        self.assertEqual(len({entry["sha256"] for entry in layouts}), 4)
        for entry in layouts:
            self.assertEqual(sum(entry["input_mod4096"].values()), 32)

        def load(name):
            return json.loads(Path(f"results/{name}.json").read_text())

        previous = load("native-lifetime")["sha256"]
        self.assertEqual(layouts[0]["sha256"], previous["before"]["ws_echo"])
        self.assertEqual(layouts[1]["sha256"], previous["after"]["ws_echo"])
        for group, a, b in (("base", 0, 1), ("pack", 1, 2), ("final", 1, 3), ("controls", 1, 2)):
            for cpu in ([10] if group == "controls" else [2, 10]):
                data = load(f"cache-{group}" + ("" if group == "controls" else str(cpu)))
                self.assertTrue(data["cache"] and data["perf"])
                self.assertEqual(data["first_cpu"], cpu)
                self.assertEqual(data["rounds"], 4 if group == "controls" else 6)
                self.assertEqual(len(summarize(data)), 8 if group == "controls" else 2)
                for version, index in (("before", a), ("after", b)):
                    self.assertEqual(data["sha256"][version]["ws_echo"], layouts[index]["sha256"])
                    self.assertEqual(data["sha256"][version]["load"], previous["after"]["load"])
                    if group == "final":
                        self.assertEqual(data["memory_kib"][version]["connections"], 512)
                        self.assertGreater(data["memory_kib"][version]["streaming"]["Rss"], 0)
