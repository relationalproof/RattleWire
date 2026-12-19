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

    def test_requested_capacity_is_checked_even_when_tcp_splits_the_batch(self):
        lines = self.trace.copy()
        lines[6] = "read(5, ..., 4104) = 16"
        row = analyze(lines, 1, 1, 4096, 2, 8192)
        self.assertEqual(row["read_requests"], {8192: 1, 4104: 1})
        with self.assertRaisesRegex(ValueError, "receive capacity"):
            analyze(lines, 1, 1, 4096, 2, 8256)
        for length in (15, 8193, "unknown"):
            lines[6] = f"read(5, ..., {length}) = 16"
            with self.assertRaises(ValueError):
                analyze(lines, 1, 1, 4096, 2, 8192)

    def test_archived_native_options_cover_the_same_exchanges(self):
        data = json.loads(Path("results/native-options.json").read_text())
        batches = data["connections"] * data["rounds"]
        self.assertEqual(batches, 512)
        self.assertEqual([(r["receive_capacity"], r["size"], r["batch"]) for r in data["rows"]],
                         [(c, size, count) for c in (None, 8192, 8256)
                          for size, count in ((4096, 1), (4096, 2), (1024, 8))])
        for row in data["rows"]:
            capacity = row["receive_capacity"] or 8192
            request = (row["size"] + 8) * row["batch"]
            count = batches * (2 if request > capacity else 1)
            self.assertEqual(row["errors"], {})
            self.assertEqual(row["replies"], batches * row["batch"])
            self.assertEqual(row["calls"]["read"], count)
            self.assertEqual(row["calls"]["sendto"], count)
            self.assertEqual(sum(row["read_requests"].values()), count)
            self.assertEqual(max(map(int, row["read_requests"])), capacity)
            self.assertEqual(row["read_requests"][str(capacity)], batches)
            for key, total in (("read_bytes", batches * request),
                               ("send_bytes", row["replies"] * (row["size"] + 4))):
                self.assertEqual(sum(int(n) * calls for n, calls in row[key].items()), total)
