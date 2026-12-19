"""Exercise the dedicated host gate without requiring reserved CPUs on CI."""
import fcntl
import json
import subprocess
import unittest
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import call, patch

from benchmarks import runner


class RunnerTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(TemporaryDirectory()))
        self.out = self.root / "run"
        stack.enter_context(patch.object(Path, "home", return_value=self.root))
        self.preflight = stack.enter_context(patch.object(runner, "preflight", return_value={"host": "cpu"}))
        self.host = stack.enter_context(patch.object(runner, "host", return_value="cpu"))
        self.build = stack.enter_context(patch.object(subprocess, "run"))
        self.confirm = stack.enter_context(patch.object(runner, "confirm"))

    def launch(self):
        runner.run(4, "5-7", "commit", self.out)

    def stage(self):
        return json.loads((self.out / "runner.json").read_text())["stage"]

    def test_runs_strict_gate_then_replays_and_never_reuses_output(self):
        self.launch()
        self.assertEqual(self.stage(), "complete")
        self.assertEqual(self.preflight.call_args_list, [call(4, "5-7", "commit")] * 2)
        self.assertEqual(self.confirm.call_args_list, [
            call(self.out, 4, "5-7", same_binary=True), call(self.out)])
        self.assertEqual(self.build.call_args_list[1].args[0],
                         ["./bazelw", "build", "//:ws_echo", "//:rattlewire"])
        self.assertIn("benchmarks.check_capacity", self.build.call_args_list[2].args[0])
        with self.assertRaises(FileExistsError):
            self.launch()
        self.assertEqual(self.stage(), "complete")

    def test_preflight_and_lock_fail_before_build(self):
        with (self.root / ".rattlewire-benchmark.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with self.assertRaisesRegex(ValueError, "lock"):
                self.launch()
        self.assertFalse(self.out.exists())
        self.preflight.side_effect = ValueError("no scheduler isolation")
        with self.assertRaisesRegex(ValueError, "isolation"):
            self.launch()
        self.assertEqual(self.stage(), "preflight")
        self.build.assert_not_called()
        self.confirm.assert_not_called()

    def test_changed_host_after_build_stops_before_measurement(self):
        self.host.return_value = "changed"
        with self.assertRaisesRegex(ValueError, "host changed"):
            self.launch()
        self.confirm.assert_not_called()

    def test_inconclusive_gate_keeps_evidence_and_does_not_replay(self):
        self.confirm.side_effect = SystemExit(3)
        with self.assertRaises(SystemExit) as error:
            self.launch()
        self.assertEqual(error.exception.code, 3)
        self.assertEqual(self.stage(), "measure")
        self.assertEqual(self.confirm.call_count, 1)

    def test_changed_toolchain_cannot_complete(self):
        self.preflight.side_effect = [{"host": "cpu", "go": "old"}, {"host": "cpu", "go": "new"}]
        with self.assertRaisesRegex(ValueError, "toolchain changed"):
            self.launch()
        self.assertEqual(self.stage(), "verify")
        self.assertEqual(self.confirm.call_count, 1)


class CheckoutTests(unittest.TestCase):
    def test_requires_exact_clean_revision(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp)
            subprocess.run(["git", "init", "-q", tmp], check=True)
            subprocess.run(["git", "-C", tmp, "-c", "user.name=Test", "-c", "user.email=t@example.org",
                            "-c", "commit.gpgsign=false", "commit", "-qm", "empty", "--allow-empty"], check=True)
            head = subprocess.check_output(["git", "-C", tmp, "rev-parse", "HEAD"], text=True).strip()
            self.assertEqual(runner.revision(path, head), head)
            with self.assertRaises(ValueError):
                runner.revision(path, head[:8])
            (path / "untracked").touch()
            with self.assertRaises(ValueError):
                runner.revision(path, head)
