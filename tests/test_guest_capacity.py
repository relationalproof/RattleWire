"""Verify the hosted VM evidence without treating it as a promotion test."""
import json
import shutil
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from benchmarks.confirm_capacity import BATCHES, SINGLE
from benchmarks.guest_capacity import review

ARCHIVE = Path("results/capacity-guest")


class GuestCapacityTests(unittest.TestCase):
    def test_every_workload_has_one_control_and_only_stable_controls_continue(self):
        rows = review(ARCHIVE)
        controls = [(s, b) for s, b, stage, *_ in rows if stage == "control"]
        self.assertEqual(controls, SINGLE + BATCHES)
        expected = [(s, b) for s, b, stage, stats, *_ in rows if stage == "control" and stats.stable_control()]
        self.assertEqual([(s, b) for s, b, stage, *_ in rows if stage == "comparison"], expected)

    def test_single_followup_needs_its_own_control(self):
        path = Path("results/capacity-guest-single")
        rows = review(path, single_only=True)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][:3], (4096, 1, "control"))
        self.assertGreater(rows[0][3].busy, .05)
        with self.assertRaises(FileNotFoundError):
            review(path)

    def test_three_blocks_are_complete_and_share_a_guest_and_load_generator(self):
        expected = None
        for block in range(1, 4):
            root = Path("results/capacity-guest-blocks") / f"block-{block}"
            host = json.loads((root / "host.json").read_text())
            self.assertEqual(host.pop("block"), block)
            control = json.loads((root / "4096-1-control.json").read_text())
            identity = (host, control["kernel"], control["sha256"])
            if expected is None:
                expected = identity
            self.assertEqual(identity, expected)
            rows = review(root, single_only=True)
            self.assertEqual(rows[0][:3], (4096, 1, "control"))
            self.assertEqual(len(rows), 2 if rows[0][3].stable_control() else 1)

    def test_guest_placement_and_binary_provenance_are_checked(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            shutil.copytree(ARCHIVE, root, dirs_exist_ok=True)
            host = root / "host.json"
            data = json.loads(host.read_text())
            data["isolated"] = str(data["placement"]["selected"][1])
            host.write_text(json.dumps(data))
            with self.assertRaisesRegex(ValueError, "placement"):
                review(root)
            shutil.copy(ARCHIVE / host.name, root)
            control = root / "4096-1-control.json"
            data = json.loads(control.read_text())
            data["sha256"]["after"]["ws_echo"] = "different server"
            control.write_text(json.dumps(data))
            with self.assertRaisesRegex(ValueError, "binary"):
                review(root)

    def test_extra_comparison_after_noisy_control_is_rejected(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            shutil.copytree(ARCHIVE, root, dirs_exist_ok=True)
            path = root / "4096-1-control.json"
            data = json.loads(path.read_text())
            data["rows"][0]["sibling_busy"] = .99
            path.write_text(json.dumps(data))
            (root / "4096-1-comparison.json").touch()
            with self.assertRaisesRegex(ValueError, "unstable control"):
                review(root)
