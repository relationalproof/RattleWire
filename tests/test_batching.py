import json
import unittest
from pathlib import Path

from benchmarks.batching import CASES, analyze


class BatchingTests(unittest.TestCase):
    def setUp(self):
        self.trace = [
            "read(5, ... ) = 162",
            "sendto(5, ...) = 129",
            "epoll_wait(4, ..., 64, -1) = 1",
            "read(5, ..., 8192) = 8192",
            "sendto(5, ...) = 4100",
            "epoll_wait(4, ..., 64, -1) = 1",
            "read(5, ..., 8192) = 16",
            "sendto(5, ...) = -1 EAGAIN (Resource temporarily unavailable)",
            "epoll_ctl(4, ...) = 0",
            "epoll_wait(4, ..., 64, -1) = 1",
            "sendto(5, ...) = 4100",
            "epoll_wait(4, ..., 64, -1) = -1 EINTR (Interrupted system call)",
        ]

    def test_excludes_upgrades_and_shutdown_and_counts_retries(self):
        row = analyze(self.trace, 1, 1, 4096, 2)
        self.assertEqual(row["calls"], dict(read=2, sendto=3, epoll_wait=3, epoll_ctl=1))
        self.assertEqual(row["read_bytes"], {8192: 1, 16: 1})
        self.assertEqual(row["send_bytes"], {4100: 2})
        self.assertEqual(row["errors"], {"sendto EAGAIN": 1})

    def test_rejects_partial_or_unrelated_exchanges(self):
        for index, line in [(0, "bad"), (1, "sendto(5, ...) = 128"), (3, "read(6, ...) = 8192"),
                            (6, "read(5, ...) = 14"), (7, "sendto(5, ...) = -1 EPIPE"),
                            (10, "sendto(5, ...) = 4000")]:
            changed = list(self.trace)
            changed[index] = line
            with self.assertRaises(ValueError):
                analyze(changed, 1, 1, 4096, 2)

    def test_archived_calls_account_for_every_wire_byte_and_readiness_event(self):
        data = json.loads(Path("results/batching.json").read_text())
        self.assertEqual([(r["size"], r["batch"]) for r in data["rows"]], CASES)
        for row in data["rows"]:
            calls = row["calls"]
            self.assertEqual(row["errors"], {})
            self.assertEqual(row["replies"], data["rounds"] * data["connections"] * row["batch"])
            header = 2 if row["size"] == 64 else 4
            for name, call, total in (("read_bytes", "read", row["replies"] * (row["size"] + header + 4)),
                                      ("send_bytes", "sendto", row["replies"] * (row["size"] + header)),
                                      ("ready_events", "epoll_wait", calls["read"])):
                self.assertEqual(sum(row[name].values()), calls[call])
                self.assertEqual(sum(int(k) * v for k, v in row[name].items()), total)
