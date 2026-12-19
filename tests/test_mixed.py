"""Replay a mixed sweep without depending on CI CPU placement or timing."""
import json
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks import mixed


class ThresholdTests(unittest.TestCase):
    def test_rate_wins_and_both_latencies_are_required(self):
        point = mixed.Finding(1.05, 5, .99, 1.05, 1.05)
        self.assertTrue(point.useful())
        self.assertTrue(point._replace(single_p99=None).useful())
        for change in (dict(rate=1.049), dict(wins=4), dict(single_p99=1.051), dict(batch_p99=1.051)):
            self.assertFalse(point._replace(**change).useful())

    def test_threshold_requires_a_contiguous_suffix_of_the_grid(self):
        point = mixed.Finding(1.1, 6, .9, 1, .9)
        points = dict.fromkeys(mixed.SHARES, point)
        self.assertEqual(mixed.threshold(points), 0)
        points[25] = point._replace(rate=1.04)
        self.assertEqual(mixed.threshold(points), 50)
        del points[50]
        self.assertEqual(mixed.threshold(points), 75)
        del points[100]
        self.assertIsNone(mixed.threshold(points))


class SweepTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.hashes = dict(ws_echo="server", load="client")
        (self.root / "hashes.json").write_text(json.dumps(self.hashes))
        start = 0
        for size, batch, percent in mixed.stages():
            for kind, before in (("control", 8256), ("comparison", 8192)):
                case = ["ws_echo", 1, size, batch, percent]
                sizes = dict(before=before, after=8256)
                data = dict(kernel="linux", isolation=dict(mode="require", selected=[3, 4],
                            siblings=[], unisolated=[]), first_cpu=3, clients="4", seconds=10,
                            rounds=6, connections=32, perf=False, memory_kib={}, fragment_after=False,
                            fragment_both=False, streaming_memory=False, cases=[case], rows=[],
                            receive_capacities=sizes, sha256=dict(before=self.hashes, after=self.hashes))
                for trial in range(1, 7):
                    for version in (["before", "after"] if trial % 2 else ["after", "before"]):
                        start += 11_000_000_000
                        count = 88000 if before == 8192 and version == "after" and percent >= 25 else 80000
                        batched = count * percent // 100
                        data["rows"].append(dict(case=case, trial=trial, version=version, count=count,
                            elapsed=10, rps=count / 10, warmup_count=300, batch=batch, batches=batched // batch,
                            singles=count-batched, p50_us=10, p95_us=20, p99_us=30, single_p99_us=30 if percent < 100 else 0,
                            batch_p99_us=30 if percent else 0, batch_percent=percent, receive_capacity=sizes[version],
                            launch_ns=start, finish_ns=start+10_500_000_000, cpu_ns=10000, runqueue_ns=0, sibling_busy=0))
                (self.root / f"{size}-{percent}-{kind}.json").write_text(json.dumps(data))

    def test_full_replay_and_launch_use_the_same_grid(self):
        with redirect_stdout(StringIO()) as output:
            results = mixed.run(self.root, quiet=True)
        self.assertEqual(len(results), 24)
        self.assertEqual(output.getvalue().count("Lowest qualifying share through 100% 25%"), 2)
        with patch.object(mixed, "binary_hashes", return_value=self.hashes), \
                patch.object(mixed, "check_binaries"), patch("subprocess.run") as launch, \
                redirect_stdout(StringIO()):
            launch.return_value.returncode = 0
            mixed.run(self.root, 3, 4)
            self.assertEqual(launch.call_count, 24)
            for i, call in enumerate(launch.call_args_list):
                cmd = call.args[0]
                self.assertEqual(cmd[cmd.index("--seconds")+1], "10")
                self.assertEqual(cmd[cmd.index("--receive-capacities")+1], "8192" if i % 2 else "8256")
                self.assertEqual(cmd[cmd.index("--isolation")+1], "require")

    def test_noisy_control_invalidates_only_its_own_point(self):
        path = self.root / "4096-50-control.json"
        stage = json.loads(path.read_text())
        stage["rows"][0].update(sibling_busy=.06)
        path.write_text(json.dumps(stage))
        with redirect_stdout(StringIO()), self.assertRaisesRegex(ValueError, "after failed control"):
            mixed.run(self.root)
        (self.root / "4096-50-comparison.json").unlink()
        with redirect_stdout(StringIO()) as output, self.assertRaises(SystemExit) as status:
            mixed.run(self.root, quiet=True)
        self.assertEqual(status.exception.code, 3)
        self.assertIn("Lowest qualifying share through 100% 75%", output.getvalue())
        self.assertIn("Lowest qualifying share through 100% 25%", output.getvalue())

    def test_replay_rejects_changed_workload_binary_environment_or_time(self):
        path = self.root / "1024-25-comparison.json"
        original = path.read_text()
        for change in (lambda d: d.update(kernel="other"), lambda d: d.update(seconds=2),
                       lambda d: d["sha256"]["before"].update(load="different"),
                       lambda d: d["rows"][0].update(launch_ns=1),
                       lambda d: d["cases"][0].__setitem__(4, 50)):
            data = json.loads(original)
            change(data)
            path.write_text(json.dumps(data))
            with redirect_stdout(StringIO()), self.assertRaises(ValueError):
                mixed.run(self.root, quiet=True)
