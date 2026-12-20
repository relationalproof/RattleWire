import json
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmarks.compare import CACHE_EVENTS, PERF_EVENTS, main, pair_order, paired_costs, perf_counters, report, summarize


class ProfileTests(unittest.TestCase):
    def setUp(self):
        self.case = ("ws_echo", 1, 64, 64)
        self.data = dict(rounds=1, cases=[self.case], perf=True, rows=[
            dict(case=self.case, version=version, trial=1, rps=128, count=128, elapsed=1,
                 batch=64, batches=2, warmup_count=64, cycles=384, instructions=960,
                 p50_us=3, p95_us=8, p99_us=10) for version in ("before", "after")
        ])

    def test_paired_costs_normalize_each_trial_and_match_by_round(self):
        rows = []
        for trial, (before, after) in enumerate(((10, 11), (100, 90), (110, 220)), 1):
            for version, cost, warmup in (("before", before, 10), ("after", after, 30)):
                rows.append(dict(trial=trial, version=version, count=100, warmup_count=warmup,
                                 cpu_ns=cost * (100 + warmup), p99_us=400 - cost))
        cpu, cheaper, latency = paired_costs(rows[::2] + rows[1::2][::-1])
        self.assertAlmostEqual(cpu, 1.1)
        self.assertEqual(cheaper, 1)
        self.assertAlmostEqual(latency, 389 / 390)

    def test_receive_syscall_controls_and_comparison(self):
        profile = json.loads(Path("results/low-batch.json").read_text())
        cases = [["ws_echo", 1, size, 1] for size in (64, 1024, 4096)]
        for kind in ("control", "comparison"):
            data = json.loads(Path(f"results/recv-{kind}.json").read_text())
            self.assertEqual(data["sha256"]["before"], profile["sha256"])
            after = data["sha256"]["after"]
            self.assertEqual(after["load"], profile["sha256"]["load"])
            self.assertEqual(after == profile["sha256"], kind == "control")
            self.assertEqual(data["isolation"], profile["placement"])
            self.assertEqual(data["cases"], cases)
            self.assertEqual((data["connections"], data["seconds"], data["rounds"]), (32, 3, 6))
            self.assertFalse(data["perf"] or data["fragment_after"] or data["fragment_both"])
            self.assertNotIn("receive_capacities", data)
            self.assertEqual([(r["trial"], r["case"], r["version"]) for r in data["rows"]],
                             [(i, c, v) for i in range(1, 7) for j, c in enumerate(cases)
                              for v in pair_order(i, j)])
            with redirect_stdout(StringIO()):
                report(data)

    def test_cpu_counters_include_warmup_but_rate_does_not(self):
        stats = summarize(self.data)[self.case, "after"]
        self.assertEqual(stats, dict(cycles=2, instructions=5, rps=128, p99_us=10, wins=0, ratio=1))

    def test_cache_counters_include_warmup_and_allow_zero_misses(self):
        self.data["cache"] = True
        for row in self.data["rows"]:
            row.update(dict.fromkeys(CACHE_EVENTS, 384))
            row["dTLB-load-misses"] = 0
        stats = summarize(self.data)[self.case, "after"]
        self.assertEqual(stats["dTLB-load-misses"], 0)
        self.assertEqual(stats["L1-dcache-load-misses"], 2)
        for bad in (None, -1, False, 1.5):
            self.data["rows"][1]["cache-misses"] = bad
            with self.assertRaisesRegex(ValueError, "invalid perf counter"):
                summarize(self.data)
        self.data["perf"] = False
        with self.assertRaisesRegex(ValueError, "require perf"):
            summarize(self.data)

    def test_perf_output_requires_each_requested_event_once(self):
        events = PERF_EVENTS + CACHE_EVENTS
        lines = [f"{i},,{name}:u,123,100.00,," for i, name in enumerate(events)]
        self.assertEqual(perf_counters("\n".join(["note", *reversed(lines)]), events),
                         {name: i for i, name in enumerate(events)})
        for replacement in ("", "<not supported>,,cycles:u,0,0.00,,",
                            "42,,cycles:u,123,81.5,,", "42,,cycles,123,100.00,,",
                            lines[0] + "\n" + lines[0]):
            with self.assertRaises(ValueError):
                perf_counters("\n".join([replacement, *lines[1:]]), events)

    def test_throughput_without_perf(self):
        self.data["perf"] = False
        self.data["rows"][1].update(elapsed=0.5, rps=256)
        self.data["rows"].reverse()
        stats = summarize(self.data)[self.case, "after"]
        self.assertEqual(stats, dict(rps=256, p99_us=10, wins=1, ratio=2))

    def test_incomplete_pair(self):
        self.data["rows"].pop()
        with self.assertRaisesRegex(ValueError, "incomplete"):
            summarize(self.data)

    def test_incomplete_warmup_batch(self):
        self.data["rows"][0]["warmup_count"] = 63
        with self.assertRaisesRegex(ValueError, "invalid measurement"):
            summarize(self.data)

    def test_native_backpressure_uses_the_previous_server_and_same_client(self):
        previous = json.loads(Path("results/callback-repeat.json").read_text())
        data = json.loads(Path("results/native-backpressure.json").read_text())
        self.assertEqual(data["sha256"]["before"], previous["sha256"]["after"])
        self.assertEqual(data["sha256"]["after"]["load"], data["sha256"]["before"]["load"])
        self.assertNotEqual(data["sha256"]["after"]["ws_echo"], data["sha256"]["before"]["ws_echo"])
        self.assertTrue(data["fragment_both"] and data["streaming_memory"] and data["perf"])
        self.assertEqual(data["cases"], [["ws_echo", 1, size, 1] for size in (64, 4096, 65536)])
        self.assertEqual(data["rounds"], 6)
        self.assertEqual(len(summarize(data)), 6)
        for version in ("before", "after"):
            samples = data["memory_kib"][version]
            self.assertEqual(samples["connections"], 512)
            self.assertGreater(samples["streaming"]["Rss"], 0)

    def test_native_lifetime_baseline_and_memory_samples(self):
        previous = json.loads(Path("results/native-backpressure.json").read_text())
        data = json.loads(Path("results/native-lifetime.json").read_text())
        self.assertEqual(data["sha256"]["before"], previous["sha256"]["after"])
        self.assertEqual(data["sha256"]["after"]["load"], data["sha256"]["before"]["load"])
        self.assertNotEqual(data["sha256"]["after"]["ws_echo"], data["sha256"]["before"]["ws_echo"])
        self.assertFalse(data["fragment_both"] or data["fragment_after"])
        self.assertTrue(data["streaming_memory"] and data["perf"])
        repeat = json.loads(Path("results/native-lifetime-repeat.json").read_text())
        self.assertNotEqual(data["first_cpu"], repeat["first_cpu"])
        for field in ("cases", "sha256", "commits", "fragment_both", "fragment_after", "streaming_memory"):
            self.assertEqual(data[field], repeat[field])
        for run in (data, repeat):
            self.assertEqual(run["rounds"], 4)
            self.assertEqual(len(summarize(run)), 8)
            for version in ("before", "after"):
                samples = run["memory_kib"][version]
                self.assertEqual(samples["connections"], 512)
                for stage in ("start", "upgraded", "streaming"):
                    self.assertGreater(samples[stage]["Rss"], 0)

    def test_http_parser_profiles(self):
        fields = json.loads(Path("results/http-fields.json").read_text())
        request = json.loads(Path("results/http-request.json").read_text())
        self.assertEqual(fields["sha256"]["after"], request["sha256"]["before"])
        for run in (fields, request):
            self.assertEqual(run["sha256"]["before"]["load"], run["sha256"]["after"]["load"])
            self.assertNotEqual(run["sha256"]["before"]["ws_echo"], run["sha256"]["after"]["ws_echo"])
            self.assertEqual(run["cases"], [["ws_echo", 1, 0, batch] for batch in (1, 64)])
            self.assertEqual(run["rounds"], 4)
            self.assertEqual(len(run["rows"]), 16)
            stats = summarize(run)
            self.assertEqual(len(stats), 4)
            for summary in stats.values():
                self.assertGreater(summary["instructions"], 0)

    def test_archived_profiles(self):
        full = json.loads(Path("results/buffers.json").read_text())
        repeat = json.loads(Path("results/buffers-recheck.json").read_text())
        self.assertEqual(full["sha256"], repeat["sha256"])
        self.assertEqual(len(summarize(full)), 26)
        self.assertEqual(len(summarize(repeat)), 4)
        self.assertEqual(len(full["rows"]), 104)
        self.assertEqual(len(repeat["rows"]), 32)

    def test_handler_runs_compare_the_same_binaries(self):
        profile = json.loads(Path("results/handlers-perf.json").read_text())
        timing = json.loads(Path("results/handlers.json").read_text())
        follow_up = json.loads(Path("results/handlers-4k.json").read_text())
        self.assertEqual(follow_up["sha256"], timing["sha256"])
        self.assertEqual(len(follow_up["rows"]), 16)
        self.assertEqual(len(summarize(follow_up)), 2)
        self.assertTrue(profile["perf"])
        self.assertFalse(timing["perf"])
        self.assertEqual(profile["sha256"], timing["sha256"])
        self.assertEqual(profile["cases"], timing["cases"])
        for run in (profile, timing):
            self.assertEqual(len(run["rows"]), 32)
            self.assertEqual(len(summarize(run)), 8)

    def test_one_worker_scheduler_time_includes_warmup(self):
        for row in self.data["rows"]:
            row.update(cpu_ns=768, runqueue_ns=96)
        summary = summarize(self.data)[self.case, "after"]
        self.assertEqual(summary["cpu_ns"], 4)
        self.assertEqual(summary["runqueue_ns"], .5)
        del self.data["rows"][0]["cpu_ns"]
        with self.assertRaisesRegex(ValueError, "CPU"):
            summarize(self.data)

    def test_runtime_trials_keep_the_server_and_client_controls_separate(self):
        def read(name):
            return json.loads(Path("results", name + ".json").read_text())

        control = read("handlers-4k-perf")
        self.assertEqual(control["sha256"], read("handlers-4k")["sha256"])
        cursor = read("cursor-perf")
        initial = read("v03-4k")
        repeat = read("v03-sched")
        perf = read("v03-perf")
        clients = read("v03-clients")
        word = read("v03-word")
        for data in (control, cursor, initial, repeat, perf, clients, word):
            self.assertEqual(len(summarize(data)), len(data["cases"]) * 2)
        self.assertEqual(initial["sha256"], repeat["sha256"])
        self.assertEqual(cursor["sha256"]["before"], control["sha256"]["after"])
        self.assertEqual(perf["sha256"]["before"], cursor["sha256"]["before"])
        self.assertEqual(perf["sha256"]["after"], initial["sha256"]["after"])
        self.assertEqual(clients["sha256"]["after"], word["sha256"]["after"])
        self.assertNotEqual(clients["sha256"]["before"]["load"], clients["sha256"]["after"]["load"])
        self.assertEqual(word["sha256"]["before"]["load"], word["sha256"]["after"]["load"])
        for name in ("ws_echo", "ws_ring"):
            self.assertEqual(clients["sha256"]["before"][name], clients["sha256"]["after"][name])
            for version in ("before", "after"):
                self.assertEqual(word["sha256"][version][name], initial["sha256"][version][name])

    def test_proof_profiles_share_the_v03_baseline(self):
        baseline = json.loads(Path("results/v03-clients.json").read_text())["sha256"]["before"]
        for name, trials in (("proofs-initial", 32), ("proofs-vectors", 32),
                             ("proofs-http", 60), ("proofs", 40)):
            with self.subTest(name=name):
                run = json.loads(Path("results", name + ".json").read_text())
                self.assertEqual(run["sha256"]["before"], baseline)
                self.assertEqual(run["sha256"]["after"]["load"], baseline["load"])
                self.assertEqual(len(run["rows"]), trials)
                self.assertEqual(len(summarize(run)), 2 * len(run["cases"]))

    def test_forwarding_comparisons(self):
        def run(name, trials):
            data = json.loads(Path("results", name + ".json").read_text())
            self.assertEqual(len(data["rows"]), trials)
            self.assertEqual(len(summarize(data)), 2 * len(data["cases"]))
            self.assertEqual(data["sha256"]["before"]["load"], data["sha256"]["after"]["load"])
            return data["sha256"]

        control = run("4k-control", 16)
        self.assertEqual(control, run("proofs", 40))
        relay = run("4k-relay", 16)
        self.assertEqual(relay["before"], control["after"])
        self.assertEqual(relay, run("relay-perf", 32))
        self.assertEqual(relay["after"], run("4k-history", 12)["after"])
        wide = run("wide-perf", 24)
        self.assertEqual(wide["before"]["load"], relay["before"]["load"])
        final = run("4k-final", 16)
        self.assertEqual(final["before"], control["after"])
        self.assertEqual(final["after"], wide["before"])

    def test_hot_buffer_measurements(self):
        import csv
        for name in ("public", "wide"):
            with Path(f"results/forward-{name}.csv").open() as data:
                rows = list(csv.DictReader(data))
            self.assertEqual(len(rows), 27)
            for i in range(0, len(rows), 3):
                self.assertEqual({r["path"] for r in rows[i:i + 3]}, {"inline", "inline_copy", "batch"})
            for row in rows:
                self.assertEqual(int(row["count"]), 1000000)
                self.assertGreater(int(row["cpu_ns"]), 0)
                self.assertGreater(int(row["elapsed_ns"]), 0)

    def test_fragmentation_mode_is_checked_for_every_row(self):
        self.data["fragment_after"] = True
        with self.assertRaisesRegex(ValueError, "fragmentation"):
            summarize(self.data)
        self.data["rows"][1]["fragmented"] = True
        self.assertEqual(len(summarize(self.data)), 2)
        self.data["fragment_both"] = True
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            summarize(self.data)
        self.data["fragment_after"] = False
        with self.assertRaisesRegex(ValueError, "fragmentation"):
            summarize(self.data)
        self.data["rows"][0]["fragmented"] = True
        self.assertEqual(len(summarize(self.data)), 2)

    def test_fragment_trials_separate_server_and_workload_changes(self):
        def read(name):
            run = json.loads(Path("results", "fragment-" + name + ".json").read_text())
            self.assertEqual(len(run["rows"]), 24)
            self.assertEqual(len(summarize(run)), 6)
            hashes = run["sha256"]
            self.assertEqual(hashes["before"]["load"], hashes["after"]["load"])
            for version in ("before", "after"):
                snapshots = run["memory_kib"][version]
                active = run.get("fragment_both") or (version == "after" and run.get("fragment_after"))
                self.assertEqual("assembling" in snapshots, bool(active))
                self.assertEqual("completed" in snapshots, bool(active))
                self.assertEqual(snapshots["connections"], 512)
            return hashes

        control = read("control")
        initial = read("pair")
        reuse = read("reuse")
        final = read("final")
        regular = read("regular")
        self.assertEqual(initial["before"], initial["after"])
        self.assertEqual(final["before"], final["after"])
        self.assertEqual(reuse["before"], initial["after"])
        self.assertEqual(reuse["after"], final["after"])
        self.assertEqual(regular["after"], final["after"])
        for binary in ("ws_echo", "ws_ring"):
            self.assertEqual(control["before"][binary], regular["before"][binary])
            self.assertEqual(control["after"][binary], initial["after"][binary])

    def test_stream_controls_reuse_identical_baseline_and_client(self):
        previous = json.loads(Path("results/fragment-regular.json").read_text())["sha256"]["after"]
        hashes = {}
        for name, rounds in (("fast", 6), ("direct", 6), ("repeat", 4)):
            data = json.loads(Path(f"results/stream-{name}.json").read_text())
            self.assertEqual(data["rounds"], rounds)
            self.assertEqual(len(data["rows"]), rounds * 6)
            self.assertEqual(len(summarize(data)), 6)
            self.assertFalse(data["fragment_after"] or data["fragment_both"])
            self.assertEqual(data["sha256"]["before"], previous)
            hashes[name] = data["sha256"]["after"]
            self.assertEqual(hashes[name]["load"], previous["load"])
        self.assertEqual(hashes["direct"], hashes["repeat"])
        self.assertNotEqual(hashes["direct"]["ws_echo"], hashes["fast"]["ws_echo"])


class ComparisonCommandTests(unittest.TestCase):
    def test_native_only_with_streaming_memory(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            for name in ("ws_echo", "load"):
                (root / name).write_bytes(name.encode())
            out = root / "comparison.json"
            args = ["compare.py", "--baseline", directory, "--candidate", directory,
                    "--load", str(root / "load"), "--out", str(out), "--rounds", "1",
                    "--case", "64", "1", "--streaming-memory"]
            with patch("sys.argv", args), redirect_stdout(StringIO()), \
                    patch("benchmarks.compare.memory", return_value={}) as memory, \
                    patch("benchmarks.compare.measure", side_effect=[{"rps": 1}, {"rps": 2}]), \
                    patch("benchmarks.compare.report"):
                main()
            result = json.loads(out.read_text())
            self.assertTrue(result["streaming_memory"])
            self.assertEqual(len(memory.call_args_list), 2)
            for call in memory.call_args_list:
                self.assertEqual(call.kwargs, {"fragments": False, "streaming": True})
            for hashes in result["sha256"].values():
                self.assertEqual(set(hashes), {"ws_echo", "load"})
