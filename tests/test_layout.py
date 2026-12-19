"""Keep the address probe separate from the timed socket runs."""
import csv
import unittest
from pathlib import Path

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
