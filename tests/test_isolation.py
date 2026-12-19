"""Check isolation decisions without depending on the CI host's CPU topology."""
import json
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks import isolation
from benchmarks.compare import report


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
