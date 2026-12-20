"""Replay the fixed-work syscall controls independently of timing."""
import json
import unittest
from pathlib import Path

from benchmarks.count_calls import CONNECTIONS, MODES, ROUNDS


class CallTests(unittest.TestCase):
    def test_isolate_cross_connection_batching(self):
        hashes = None
        for clients in (1, CONNECTIONS):
            data = json.loads(Path(f"results/saturation/calls-{clients}.json").read_text())
            self.assertEqual(data["connections"], clients)
            replies = clients * data["rounds"]
            self.assertEqual(replies, CONNECTIONS * ROUNDS)
            self.assertEqual(set(data["sha256"]), {path for path, _ in MODES.values()})
            if hashes is not None:
                self.assertEqual(hashes, data["sha256"])
            hashes = data["sha256"]
            calls = data["calls"]
            self.assertEqual(set(calls), set(MODES))
            for row in calls.values():
                self.assertEqual(row["total"], sum(n for k, n in row.items() if k != "total"))
            for name, read in (("rattle", "read"), ("epoll", "recvfrom")):
                for op in (read, "sendto"):
                    # Upgrade, checked messages and close handshake.
                    self.assertEqual(calls[name][op], replies + 2 * clients)
            single = calls["ring1"]["io_uring_enter"]
            batched = calls["ring64"]["io_uring_enter"]
            if clients == 1:
                self.assertEqual(single, batched)
            else:
                self.assertLess(batched, single)
