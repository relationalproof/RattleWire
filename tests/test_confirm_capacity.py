"""Exercise the capacity decision using synthetic and archived rows, never CI timing."""
import json
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks.confirm_capacity import PHASES, confirm
from benchmarks.isolation import paired_stats


class ConfirmationTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        hashes = {"8192": "base", "8256": "next", "load": "load"}
        (self.path / "hashes.json").write_text(json.dumps(hashes))
        for phase, cases in PHASES:
            for kind in ("control", "comparison"):
                new = dict(ws_echo="next", load="load")
                old = dict(ws_echo="base", load="load")
                data = dict(kernel="linux", isolation=dict(mode="require", selected=[2, 3], siblings=[],
                            unisolated=[]), first_cpu=2, clients="3", rounds=6, seconds=2, connections=32,
                            fragment_after=False, fragment_both=False, perf=False, memory_kib={},
                            sha256=dict(before=new if kind == "control" else old, after=new),
                            cases=[["ws_echo", 1, *case] for case in cases], rows=[])
                for trial in range(1, 7):
                    for i, case in enumerate(data["cases"]):
                        batch = case[3]
                        versions = ["before", "after"]
                        if (trial + i) % 2 == 0:
                            versions.reverse()
                        for version in versions:
                            data["rows"].append(dict(trial=trial, case=case, version=version,
                                batch=batch, batches=1000, count=1000*batch, elapsed=2, rps=500*batch,
                                warmup_count=0, p50_us=1, p95_us=2, p99_us=3, cpu_ns=100,
                                runqueue_ns=1, sibling_busy=.01))
                (self.path / f"{phase}-{kind}.json").write_text(json.dumps(data))

    def test_four_stages_replay_only_with_matching_identity_and_order(self):
        with redirect_stdout(StringIO()) as out:
            confirm(self.path)
        self.assertIn("All four stages passed", out.getvalue())
        path = self.path / "batches-comparison.json"
        original = path.read_text()
        for change in (lambda d: d["sha256"]["after"].update(load="changed"),
                       lambda d: d["sha256"]["before"].update(ws_echo="next"),
                       lambda d: d["isolation"].update(selected=[4, 5]),
                       lambda d: d.update(kernel="other"),
                       lambda d: d.update(seconds=1),
                       lambda d: d["rows"].reverse()):
            data = json.loads(original)
            change(data)
            path.write_text(json.dumps(data))
            with redirect_stdout(StringIO()), self.assertRaises(ValueError):
                confirm(self.path)

    def test_observations_cannot_pass_strict_confirmation(self):
        path = self.path / "single-control.json"
        data = json.loads(path.read_text())
        data["isolation"]["mode"] = "observe"
        path.write_text(json.dumps(data))
        with redirect_stdout(StringIO()), self.assertRaisesRegex(ValueError, "requires isolated"):
            confirm(self.path)

    def test_regression_stops_before_batches(self):
        path = self.path / "single-comparison.json"
        data = json.loads(path.read_text())
        for row in data["rows"]:
            if row["version"] == "after":
                row.update(rps=450, count=900, batches=900)
        path.write_text(json.dumps(data))
        (self.path / "batches-control.json").unlink()
        with redirect_stdout(StringIO()), self.assertRaises(SystemExit) as status:
            confirm(self.path)
        self.assertEqual(status.exception.code, 1)

    def test_failed_preflight_skips_comparison(self):
        with patch("benchmarks.confirm_capacity.binary_hashes", return_value={"8192": "a", "8256": "b"}), \
                patch("benchmarks.confirm_capacity.check_binaries"), \
                patch("benchmarks.confirm_capacity.subprocess.run") as run, \
                redirect_stdout(StringIO()), self.assertRaises(SystemExit) as status:
            run.return_value.returncode = 2
            confirm(self.path, 2, "3")
        self.assertEqual(status.exception.code, 2)
        self.assertEqual(run.call_count, 1)
        args = run.call_args.args[0]
        self.assertIn("require", args)
        self.assertEqual(args[args.index("--baseline")+1], args[args.index("--candidate")+1])

    def single_binary_fixture(self):
        hashes = dict(ws_echo="same", load="load")
        (self.path / "hashes.json").write_text(json.dumps(hashes))
        for phase, _ in PHASES:
            for kind in ("control", "comparison"):
                path = self.path / f"{phase}-{kind}.json"
                data = json.loads(path.read_text())
                data["sha256"] = dict(before=hashes, after=hashes)
                sizes = dict(before=8256 if kind == "control" else 8192, after=8256)
                data["receive_capacities"] = sizes
                for row in data["rows"]:
                    row["receive_capacity"] = sizes[row["version"]]
                path.write_text(json.dumps(data))
        return hashes

    def test_single_binary_launch_and_replay_check_both_control_settings(self):
        hashes = self.single_binary_fixture()
        with patch("benchmarks.confirm_capacity.binary_hashes", return_value=hashes), \
                patch("benchmarks.confirm_capacity.check_binaries") as verify, \
                patch("benchmarks.confirm_capacity.subprocess.run") as run, redirect_stdout(StringIO()):
            run.return_value.returncode = 0
            confirm(self.path, 2, "3", same_binary=True)
            self.assertEqual(run.call_count, 4)
            self.assertEqual(verify.call_count, 4)
            for call, before in zip(run.call_args_list, ["8256", "8192"] * 2):
                cmd = call.args[0]
                self.assertNotIn("--baseline", cmd)
                self.assertEqual(cmd[cmd.index("--candidate") + 1], "bazel-bin")
                self.assertEqual(cmd[cmd.index("--isolation") + 1], "require")
                i = cmd.index("--receive-capacities")
                self.assertEqual(cmd[i+1:i+3], [before, "8256"])
        with redirect_stdout(StringIO()) as log:
            confirm(self.path)
        self.assertIn("All four stages passed", log.getvalue())
        for name in ("single-control", "batches-comparison"):
            path = self.path / f"{name}.json"
            original = path.read_text()
            data = json.loads(original)
            data["receive_capacities"]["before"] = 8192 if name.endswith("control") else 8256
            for row in data["rows"]:
                row["receive_capacity"] = data["receive_capacities"][row["version"]]
            path.write_text(json.dumps(data))
            with redirect_stdout(StringIO()), self.assertRaisesRegex(ValueError, "single-binary"):
                confirm(self.path)
            path.write_text(original)

    def test_long_run_requires_matching_duration_and_disjoint_client_intervals(self):
        hashes = self.single_binary_fixture()
        with redirect_stdout(StringIO()), self.assertRaisesRegex(ValueError, "configuration"):
            confirm(self.path, long_run=True)
        stages = [self.path / f"{name}-{kind}.json" for name, _ in PHASES
                  for kind in ("control", "comparison")]
        start = 0
        for path in stages:
            data = json.loads(path.read_text())
            data["seconds"] = 10
            for row in data["rows"]:
                start += 11_000_000_000
                row.update(launch_ns=start, finish_ns=start + 10_500_000_000, elapsed=10,
                           batches=5000, count=5000 * row["batch"])
            path.write_text(json.dumps(data))
        with patch("benchmarks.confirm_capacity.binary_hashes", return_value=hashes), \
                patch("benchmarks.confirm_capacity.check_binaries"), \
                patch("benchmarks.confirm_capacity.subprocess.run") as run, redirect_stdout(StringIO()):
            run.return_value.returncode = 0
            confirm(self.path, 2, "3", same_binary=True, long_run=True)
            self.assertEqual(run.call_count, 4)
            for call in run.call_args_list:
                cmd = call.args[0]
                self.assertIn("--timestamps", cmd)
                self.assertEqual(cmd[cmd.index("--seconds") + 1], "10")
            confirm(self.path, long_run=True)
            with self.assertRaisesRegex(ValueError, "configuration"):
                confirm(self.path)
        path = stages[1]
        original = path.read_text()
        data = json.loads(original)
        data["rows"][0].update(launch_ns=1, finish_ns=10_500_000_001)
        path.write_text(json.dumps(data))
        with redirect_stdout(StringIO()), self.assertRaisesRegex(ValueError, "client interval"):
            confirm(self.path, long_run=True)
        for change in (lambda r: r.pop("launch_ns"), lambda r: r.update(launch_ns=1),
                       lambda r: r.update(finish_ns=r["launch_ns"] + 10_000_000_000),
                       lambda r: r.update(elapsed=2)):
            data = json.loads(original)
            change(data["rows"][1])
            path.write_text(json.dumps(data))
            with redirect_stdout(StringIO()), self.assertRaisesRegex(ValueError, "client interval"):
                confirm(self.path, long_run=True)

    def test_same_binary_control_drift_blocks_a_comparison(self):
        self.single_binary_fixture()
        path = self.path / "single-control.json"
        data = json.loads(path.read_text())
        for row in data["rows"]:
            if row["version"] == "after":
                row.update(rps=550, count=1100, batches=1100)
        path.write_text(json.dumps(data))
        (self.path / "single-comparison.json").unlink()
        with redirect_stdout(StringIO()), self.assertRaises(SystemExit) as status:
            confirm(self.path)
        self.assertEqual(status.exception.code, 3)


class IsolatedPilotTests(unittest.TestCase):
    def test_replay_stops_at_single_control_only_on_scatter(self):
        root = Path("results/options-2core-isolated")
        self.assertEqual({p.name for p in root.glob("*.json")},
                         {"hashes.json", "partition.json", "single-control.json"})
        data = json.loads((root / "single-control.json").read_text())
        pilot = json.loads(Path("results/options-2core-aa.json").read_text())
        for key in ("sha256", "kernel", "first_cpu", "clients", "receive_capacities"):
            self.assertEqual(data[key], pilot[key])
        self.assertEqual(data["isolation"], dict(pilot["isolation"], mode="require", unisolated=[]))
        with redirect_stdout(StringIO()), self.assertRaises(SystemExit) as result:
            confirm(root)
        self.assertEqual(result.exception.code, 3)

        stats = paired_stats(data["rows"], data["rounds"])
        self.assertAlmostEqual(stats.scatter, .0333, places=4)
        self.assertFalse(stats.stable_control())
        self.assertTrue(stats._replace(scatter=.03).stable_control())
        self.assertTrue(all(set(row["sibling_activity"]) == {"9", "10"} for row in data["rows"]))

    def test_partition_returned_to_the_initial_cpu_sets(self):
        states = json.loads(Path("results/options-2core-isolated/partition.json").read_text())
        self.assertEqual(states["before"], states["restored"])
        self.assertEqual(states["start"], states["end"])
        self.assertEqual(states["before"]["cpuset.cpus.isolated"], "")
        self.assertEqual(states["start"]["cpuset.cpus.isolated"], "1-2,9-10")
        for scope in ("", "system.slice/", "user.slice/"):
            self.assertEqual(states["before"][scope + "cpuset.cpus.effective"], "0-15")
            self.assertEqual(states["start"][scope + "cpuset.cpus.effective"], "0,3-8,11-15")
