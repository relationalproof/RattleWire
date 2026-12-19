"""Check isolation decisions without depending on the CI host's CPU topology."""
import json
import shutil
import subprocess
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks import isolation
from benchmarks.compare import main, report


class PlacementTests(unittest.TestCase):
    def test_physical_cores_and_isolation_sources(self):
        with TemporaryDirectory() as temp, patch.object(isolation, "SYS", Path(temp)), \
                patch.object(isolation, "PARTITIONS", Path(temp, "partition")), \
                patch("os.sched_getaffinity", return_value={0, 1, 2}):
            root = Path(temp)
            (root / "online").write_text("0-3\n")
            (root / "isolated").write_text("0-1\n")
            for n in range(4):
                path = root / f"cpu{n}/topology"
                path.mkdir(parents=True)
                (path / "thread_siblings_list").write_text("0,2" if n % 2 == 0 else "1,3")
            plan = isolation.placement(0, "1", "observe")
            self.assertEqual(plan["unisolated"], [2, 3])
            with self.assertRaisesRegex(ValueError, "no scheduler isolation"):
                isolation.placement(0, "1", "require")
            isolation.PARTITIONS.write_text("2-3\n")
            plan = isolation.placement(0, "1", "require")
            self.assertEqual(plan["siblings"], [2, 3])
            self.assertEqual(plan["unisolated"], [])
            for invalid in ("0", "1-2", "3", "4", "1:2", "2-1", "", "-1"):
                with self.assertRaises(ValueError):
                    isolation.placement(0, invalid, "observe")

    def test_sibling_peak_and_accounting_errors(self):
        text = "cpu 1 2 3\ncpu2 1 2 3 70 10 4 5 5 99 99\nintr 4\n"
        with patch.object(Path, "read_text", return_value=text):
            self.assertEqual(isolation.snapshot(dict(siblings=[2])), {2: (20, 80)})
            with self.assertRaises(ValueError):
                isolation.snapshot(dict(siblings=[1, 2]))
        self.assertEqual(isolation.sibling_busy({}, {}), 0)
        self.assertEqual(isolation.sibling_busy({2: (1, 1), 3: (0, 0)}, {2: (3, 9), 3: (0, 8)}), .2)
        for invalid in ({}, {2: (0, 2)}, {2: (1, 1)}):
            with self.assertRaises(ValueError):
                isolation.sibling_busy({2: (1, 1)}, invalid)


class RegressionTests(unittest.TestCase):
    def setUp(self):
        case = ["ws_echo", 1, 4096, 1]
        self.data = dict(rounds=6, seconds=1, cases=[case], perf=False, memory_kib={},
                         first_cpu=0, clients="1",
                         isolation=dict(mode="require", selected=[0, 1], siblings=[], unisolated=[]),
                         sha256={k: dict(load="same", ws_echo=k) for k in ("before", "after")}, rows=[])
        for i in range(6):
            for version in ("before", "after"):
                self.data["rows"].append(dict(version=version, trial=i+1, case=case, count=100,
                    batch=1, batches=100, warmup_count=5, rps=100, elapsed=1, p50_us=2, p95_us=5,
                    p99_us=8, cpu_ns=99, runqueue_ns=1, sibling_busy=0))

    def evaluate(self, rates):
        for row, rate in zip(self.data["rows"][1::2], rates):
            row.update(rps=rate, count=rate, batches=rate)
        with redirect_stdout(StringIO()) as out:
            report(self.data)
        return out.getvalue()

    def test_observations_report_each_sibling_and_worker_wait_separately(self):
        self.data["isolation"].update(mode="observe", siblings=[8, 9])
        for i, row in enumerate(self.data["rows"]):
            activity = {"8": .05 if i else .06, "9": .07 if i < 3 else 0}
            row.update(sibling_activity=activity, sibling_busy=max(activity.values()))
        self.data["rows"][1].update(cpu_ns=90, runqueue_ns=10)
        log = self.evaluate([100] * 6)
        self.assertIn("worker wait 1/12", log)
        self.assertIn("CPU 8 busy 1/12 (peak 6.0%)", log)
        self.assertIn("CPU 9 busy 3/12 (peak 7.0%)", log)
        self.data["rows"][1]["sibling_busy"] = 0
        with self.assertRaisesRegex(ValueError, "per-CPU"):
            self.evaluate([100] * 6)

    def test_tick_breakdown_reconciles_activity_and_preserves_the_gate(self):
        plan = self.data["isolation"]
        plan.update(siblings=[10])
        text = ["cpu10 1 2 3 40 5 6 7 8 90 99", "cpu10 2 2 5 130 6 7 12 8 91 99"]
        with patch.object(Path, "read_text", side_effect=text):
            start = isolation.tick_snapshot(plan)
            end = isolation.tick_snapshot(plan)
        ticks = isolation.tick_deltas(start, end)
        self.assertEqual(ticks, {"10": dict(user=1, nice=0, system=2, irq=1, softirq=5, steal=0, rest=91)})
        with self.assertRaisesRegex(ValueError, "topology"):
            isolation.tick_deltas(start, {})
        for row in self.data["rows"]:
            row.update(sibling_busy=0, sibling_activity={"10": 0},
                       sibling_ticks={"10": dict.fromkeys(isolation.BUSY_FIELDS, 0) | {"rest": 100}})
        row.update(sibling_busy=.09, sibling_activity={"10": .09}, sibling_ticks=ticks)
        with redirect_stdout(StringIO()) as out, self.assertRaises(SystemExit) as status:
            report(self.data)
        self.assertEqual(status.exception.code, 3)
        self.assertIn("Trial 6 after CPU 10 ticks user=1 nice=0 system=2 irq=1 softirq=5", out.getvalue())
        for bad in (None, {}, {"10": {}}, {"10": dict(ticks["10"], user=True)},
                    {"10": dict(ticks["10"], irq=-1)}, {"10": dict(ticks["10"], softirq=0)}):
            row["sibling_ticks"] = bad
            with self.assertRaisesRegex(ValueError, "tick"):
                self.evaluate([100] * 6)

    def test_gate_uses_pairs_and_rejects_noise(self):
        self.assertIn("pass", self.evaluate([95] * 6))
        with self.assertRaises(SystemExit) as result:
            self.evaluate([90] * 5 + [101])
        self.assertEqual(result.exception.code, 1)
        for rates in ([90] * 4 + [105] * 2, [75, 80, 85, 95, 98, 99]):
            with self.assertRaises(SystemExit) as result:
                self.evaluate(rates)
            self.assertEqual(result.exception.code, 3)
        for field in ("sibling_busy", "runqueue_ns"):
            row = self.data["rows"][0]
            old = row[field]
            row[field] = .06 if field == "sibling_busy" else 6
            with self.assertRaises(SystemExit) as result:
                self.evaluate([100] * 6)
            self.assertEqual(result.exception.code, 3)
            row[field] = old

    def test_identical_build_drift_invalidates_control_in_both_directions(self):
        self.data["sha256"]["after"]["ws_echo"] = "before"
        for rate in (94, 106):
            with self.assertRaises(SystemExit) as result:
                self.evaluate([rate] * 6)
            self.assertEqual(result.exception.code, 3)
        self.assertIn("pass", self.evaluate([100] * 6))

    def test_shared_host_records_use_the_expected_control_and_builds(self):
        baseline = json.loads(Path("results/cache-final2.json").read_text())
        for name in ("aa", "ab", "ab-repeat"):
            data = json.loads(Path(f"results/scheduler-{name}.json").read_text())
            self.assertEqual(data["sha256"]["after"], baseline["sha256"]["after"])
            self.assertEqual(data["sha256"]["before"], baseline["sha256"]["after" if name == "aa" else "before"])
            self.assertEqual(data["isolation"]["mode"], "observe")
            self.assertTrue(data["isolation"]["unisolated"])
            self.assertEqual(len(data["rows"]), 36)
            with redirect_stdout(StringIO()) as out:
                report(data)
            self.assertEqual(out.getvalue().count("observed paired"), 3)

    def test_observation_never_gates_even_on_large_changes(self):
        self.data["isolation"]["unisolated"] = [0]
        with self.assertRaisesRegex(ValueError, "isolation"):
            self.evaluate([50] * 6)
        self.data["isolation"]["mode"] = "observe"
        self.assertIn("observed", self.evaluate([50] * 6))
        self.data["rows"][0]["sibling_busy"] = float("nan")
        with self.assertRaisesRegex(ValueError, "scheduling"):
            self.evaluate([100] * 6)

    def test_strict_cli_archives_complete_pairs_and_replays_verdict(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            for name in ("before", "after"):
                (root / name).mkdir()
                (root / name / "ws_echo").write_text(name)
            (root / "load").write_text("client")
            target = root / "comparison.json"
            args = ["compare.py", "--baseline", str(root / "before"), "--candidate", str(root / "after"),
                    "--load", str(root / "load"), "--out", str(target), "--first-cpu", "0", "--clients", "1",
                    "--rounds", "6", "--case", "4096", "1", "--isolation", "require"]

            def measure(path, *args, **kwargs):
                n = 91 if path.name == "after" else 100
                return dict(self.data["rows"][0], count=n, batches=n, rps=n)

            with patch("sys.argv", args), patch("benchmarks.compare.memory", return_value={}), \
                    patch("benchmarks.compare.measure", side_effect=measure), \
                    patch.object(isolation, "placement", return_value=self.data["isolation"]), \
                    redirect_stdout(StringIO()), self.assertRaises(SystemExit) as status:
                main()
            self.assertEqual(status.exception.code, 1)
            archived = json.loads(target.read_text())
            self.assertEqual([r["version"] for r in archived["rows"]], ["before", "after", "after", "before"] * 3)
            with redirect_stdout(StringIO()), self.assertRaises(SystemExit) as replay:
                report(archived)
            self.assertEqual(replay.exception.code, 1)

    def test_runner_stops_on_inconclusive_control_and_propagates_regression(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "tools").mkdir()
            shutil.copy("tools/test-regression", root / "tools")
            (root / "compare.py").write_text("""
import sys
from pathlib import Path
def option(flag):
    return sys.argv[sys.argv.index(flag) + 1]
assert option("--isolation") == "require"
assert option("--candidate") == "new"
Path(option("--out")).write_text(option("--baseline"))
if option("--baseline") == "new":
    sys.exit(3 if Path("noise").exists() else 0)
sys.exit(1)
""")
            command = ["bash", "tools/test-regression", "old", "new", "2", "3-7"]
            (root / "noise").touch()
            self.assertEqual(subprocess.run(command, cwd=root).returncode, 3)
            self.assertEqual((root / "build/control.json").read_text(), "new")
            self.assertFalse((root / "build/regression.json").exists())
            (root / "noise").unlink()
            self.assertEqual(subprocess.run(command, cwd=root).returncode, 1)
            self.assertEqual((root / "build/regression.json").read_text(), "old")


class ControlStatisticsTests(unittest.TestCase):
    def test_control_limits_include_exact_boundaries(self):
        stats = isolation.PairedStats(1.05, .03, .05, .05, 0)
        self.assertTrue(stats.stable_control())
        self.assertTrue(stats._replace(center=.95).stable_control())
        for field, value in (("center", 1.051), ("center", .949), ("busy", .051),
                             ("wait", .051), ("scatter", .031)):
            self.assertFalse(stats._replace(**{field: value}).stable_control())

    def test_medians_are_taken_after_pairing_and_use_worst_scheduling_sample(self):
        rows = [dict(trial=i, version=v, rps=rate, cpu_ns=99, runqueue_ns=1, sibling_busy=.01)
                for i, rates in enumerate([(10, 9), (20, 22), (50, 50)], 1)
                for v, rate in zip(("before", "after"), rates)]
        rows[0].update(cpu_ns=96, runqueue_ns=4)
        rows[-1].update(sibling_busy=.08)
        stats = isolation.paired_stats(rows[::-1], 3)
        self.assertEqual(stats.center, 1)
        self.assertAlmostEqual(stats.scatter, .1)
        self.assertEqual((stats.wait, stats.busy, stats.slower), (.04, .08, 1))
        self.assertFalse(stats.stable_control())


class BackgroundTests(unittest.TestCase):
    def test_each_cpu_gets_two_second_windows_and_a_strict_five_percent_limit(self):
        counters = [{1: (0, 0), 9: (0, 0)}, {1: (6, 94), 9: (5, 95)}, {1: (6, 194), 9: (15, 185)}]
        with patch.object(isolation, "snapshot", side_effect=counters), patch("time.sleep") as sleep:
            result = isolation.background(dict(selected=[1], siblings=[9]), 2)
        self.assertEqual(sleep.call_count, 2)
        sleep.assert_called_with(2)
        self.assertEqual(result[1], dict(mean=.03, peak=.06, above_limit=1))
        self.assertAlmostEqual(result[9]["mean"], .075)
        self.assertEqual(result[9]["above_limit"], 1)
        with self.assertRaises(ValueError):
            isolation.background({}, 0)

    def test_probe_distinguishes_unreserved_cpus_from_noisy_siblings(self):
        for missing, noisy, expected in (([9], 1, 2), ([], 1, 3), ([], 0, 0)):
            plan = dict(selected=[1], siblings=[9], unisolated=missing)
            activity = {1: dict(above_limit=1), 9: dict(above_limit=noisy)}
            with patch("sys.argv", ["isolation.py", "--worker", "1", "--clients", "2"]), \
                    patch.object(isolation, "placement", return_value=plan), \
                    patch.object(isolation, "background", return_value=activity), redirect_stdout(StringIO()) as out:
                if expected:
                    with self.assertRaises(SystemExit) as status:
                        isolation.main()
                    self.assertEqual(status.exception.code, expected)
                else:
                    isolation.main()
                self.assertEqual(json.loads(out.getvalue())["placement"], plan)


class SiblingActivityTests(unittest.TestCase):
    def test_per_cpu_deltas_survive_json_and_preserve_the_gate_peak(self):
        a, b = {9: (8, 3), 10: (5, 10)}, {9: (9, 22), 10: (8, 27)}
        activity = isolation.sibling_activity(a, b)
        self.assertEqual(activity, {"9": .05, "10": .15})
        row = dict(sibling_busy=isolation.sibling_busy(a, b), sibling_activity=activity)
        self.assertEqual(row["sibling_busy"], .15)
        isolation.validate_activity(json.loads(json.dumps([row])), [9, 10])
        isolation.validate_activity([dict(sibling_busy=0, sibling_activity={})], [])
        for bad in (dict(sibling_busy=.15), dict(row, sibling_busy=0),
                    dict(row, sibling_activity={"10": .15}),
                    dict(row, sibling_activity={"9": -.01, "10": .15}),
                    dict(row, sibling_activity={"9": float("nan"), "10": .15})):
            with self.assertRaisesRegex(ValueError, "per-CPU"):
                isolation.validate_activity([row, bad], [9, 10])
