"""Capacity comparisons use one executable and two independently checked settings."""
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks import isolation
from benchmarks.compare import main, report


class ReceiveComparisonTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for name in ("ws_echo", "load"):
            (self.root / name).write_bytes(name.encode())
        self.out = self.root / "comparison.json"
        self.plan = dict(mode="require", selected=[0, 1], siblings=[], unisolated=[])
        self.args = ["compare.py", "--candidate", str(self.root), "--load", str(self.root / "load"),
                     "--first-cpu", "0", "--clients", "1", "--rounds", "6", "--case", "4096", "1",
                     "--isolation", "require", "--out", str(self.out), "--receive-capacities"]

    def collect(self, before, after, rate):
        order = [before, after, after, before] * 3
        samples = iter([100, rate, rate, 100] * 3)

        def measure(*args, **kwargs):
            n = next(samples)
            return dict(rps=n, elapsed=1, count=n, batches=n, batch=1, warmup_count=0,
                        cpu_ns=100, runqueue_ns=1, sibling_busy=0, p50_us=1, p95_us=2, p99_us=3)

        with patch("sys.argv", self.args + [str(before), str(after)]), redirect_stdout(StringIO()), \
                patch.object(isolation, "placement", return_value=self.plan), \
                patch("benchmarks.compare.memory", return_value={}) as memory, \
                patch("benchmarks.compare.measure", side_effect=measure) as timed:
            try:
                main()
            except SystemExit as error:
                code = error.code
            else:
                code = 0
        for calls, expected in ((memory.call_args_list, [before, after]), (timed.call_args_list, order)):
            self.assertEqual([call.kwargs["extra_args"] for call in calls],
                             [("--receive-capacity", str(n)) for n in expected])
        for call in timed.call_args_list:
            self.assertEqual(call.args[:2], (self.root, self.root / "load"))
        data = json.loads(self.out.read_text())
        self.assertEqual(data["sha256"]["before"], data["sha256"]["after"])
        self.assertEqual([row["receive_capacity"] for row in data["rows"]], order)
        return code, data

    def test_same_hash_is_a_control_only_for_the_same_setting(self):
        for before, after, rate, expected in ((8256, 8256, 110, 3), (8192, 8192, 90, 3),
                                              (8192, 8256, 110, 0), (8256, 8192, 90, 1)):
            with self.subTest(before=before, after=after, rate=rate):
                code, data = self.collect(before, after, rate)
                self.assertEqual(code, expected)
                with redirect_stdout(StringIO()) as log:
                    if expected:
                        with self.assertRaises(SystemExit) as replay:
                            report(data)
                        self.assertEqual(replay.exception.code, expected)
                    else:
                        report(data)
                self.assertIn("A/A" if before == after else "A/B", log.getvalue())

    def test_replay_rejects_mixed_settings_binaries_and_run_order(self):
        _, original = self.collect(8192, 8256, 100)
        for change in (lambda d: d.pop("receive_capacities"),
                       lambda d: d.pop("isolation"),
                       lambda d: d["rows"][0].pop("receive_capacity"),
                       lambda d: d["rows"][0].update(receive_capacity=8256),
                       lambda d: d["receive_capacities"].update(before=8208),
                       lambda d: d["sha256"]["after"].update(load="other"),
                       lambda d: d["sha256"]["before"].update(ws_echo="other"),
                       lambda d: d["rows"].reverse(),
                       lambda d: d.update(fragment_after=True)):
            data = deepcopy(original)
            change(data)
            with self.assertRaises(ValueError):
                report(data)

    def test_invalid_comparisons_fail_before_launch(self):
        for options in (["8192", "8208"], ["8192", "8256", "--baseline", "."],
                        ["8192", "8256", "--baseline-load", "other"], ["8192", "8256", "--fragment-after"]):
            with patch("sys.argv", self.args + options), redirect_stderr(StringIO()), \
                    patch.object(isolation, "placement") as plan, self.assertRaises(SystemExit) as error:
                main()
            self.assertEqual(error.exception.code, 2)
            plan.assert_not_called()


class ArchivedReceiveTests(unittest.TestCase):
    def read_observations(self, prefix):
        traced = json.loads(Path("results/native-options.json").read_text())
        aa, ab = [json.loads(Path(f"results/{prefix}-{name}.json").read_text()) for name in ("aa", "ab")]
        for key in ("kernel", "sha256", "first_cpu", "clients", "isolation", "cases"):
            self.assertEqual(aa[key], ab[key])
        self.assertEqual(aa["sha256"]["before"]["ws_echo"], traced["sha256"]["ws_echo"])
        self.assertEqual(aa["isolation"]["mode"], "observe")
        self.assertEqual(aa["cases"], [["ws_echo", 1, 4096, 1], ["ws_echo", 1, 4096, 2],
                                       ["ws_echo", 1, 1024, 8]])
        for data, before in ((aa, 8256), (ab, 8192)):
            self.assertEqual(data["receive_capacities"], dict(before=before, after=8256))
            self.assertEqual((data["rounds"], data["seconds"], data["connections"]), (6, 2, 32))
            with redirect_stdout(StringIO()) as log:
                report(data)
            self.assertEqual(log.getvalue().count("observed paired"), 3)
        return aa, ab

    def test_observed_pairs_match_the_traced_executable_and_remain_observations(self):
        for data in self.read_observations("options"):
            for case in data["cases"]:
                rows = [r for r in data["rows"] if r["case"] == case]
                self.assertTrue(isolation.paired_stats(rows, data["rounds"]).noisy())

    def test_two_core_pilot_explains_control_noise_with_the_same_binaries(self):
        aa, ab = self.read_observations("options-2core")
        previous = json.loads(Path("results/options-aa.json").read_text())
        self.assertEqual(aa["sha256"], previous["sha256"])
        self.assertEqual(aa["isolation"], dict(mode="observe", selected=[1, 2], siblings=[9, 10],
                                               unisolated=[1, 2, 9, 10]))
        for row in aa["rows"] + ab["rows"]:
            self.assertEqual(set(row["sibling_activity"]), {"9", "10"})
        for case in aa["cases"]:
            rows = [row for row in aa["rows"] if row["case"] == case]
            stats = isolation.paired_stats(rows, aa["rounds"])
            self.assertLessEqual(stats.wait, .05)
            self.assertGreater(stats.busy, .05)
            self.assertFalse(stats.stable_control())
        for data, expected in ((aa, (2, 13, 15)), (ab, (12, 6, 16))):
            rows = data["rows"]
            counts = [sum(r["sibling_activity"][cpu] > .05 for r in rows) for cpu in ("9", "10")]
            self.assertEqual((*counts, sum(r["sibling_busy"] > .05 for r in rows)), expected)
            self.assertLessEqual(max(map(isolation.wait_share, rows)), .05)
