"""The mutation runner must attribute each diagnostic to its own build."""
import io
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from subprocess import CompletedProcess
from unittest.mock import patch

import check_proof


def failure(name, diagnostic):
    return (f"ERROR: /tmp/{name}/BUILD.bazel:3:15: Checking the theorem of "
            f"//{name}:wire_core failed: (Exit 1)\nerror: {diagnostic}\n")


class ProofRunnerTests(unittest.TestCase):
    def setUp(self):
        self.mutations = [m for m in check_proof.MUTATIONS if m[0] == "request"][:2]
        self.diagnostics = [row[-1] for row in self.mutations]

    def test_mixed_targets_require_the_matching_crate_and_package(self):
        core, server, runtime = "mutation_core_a", "mutation_echo_b", "mutation_runtime_c"
        self.assertEqual(check_proof.label(core), f"//{core}:wire_core")
        self.assertEqual(check_proof.label(server), f"//{server}:wire_echo")
        self.assertEqual(check_proof.label(runtime), f"//{runtime}:wire_runtime")
        output = (failure("mutation_unrelated_a", "ignored") +
                  failure(runtime, "unrelated") + failure(core, "clause-called") +
                  failure(runtime, "clause-resume").replace(":wire_core", ":wire_runtime") +
                  failure(server, "clause-streamed").replace(":wire_core", ":wire_echo"))
        errors = list(check_proof.failures(output))
        self.assertEqual([name for name, _ in errors], [core, runtime, server])
        self.assertIn("clause-resume", errors[1][1])
        self.assertIn("clause-streamed", errors[2][1])

    def test_out_of_order_failures(self):
        def build(packages):
            first, second = packages
            self.assertNotEqual(first, second)
            for name, (_, original, changed, _) in zip(packages, self.mutations):
                path = Path(name, "src/request.rt")
                self.assertNotIn(original, path.read_text())
                self.assertIn(changed, path.read_text())
            return CompletedProcess([], 1, failure(second, self.diagnostics[1]) +
                                    failure(first, self.diagnostics[0]))

        with patch.object(check_proof, "build", side_effect=build) as mocked:
            with redirect_stdout(io.StringIO()):
                check_proof.check_batch(self.mutations)
        self.assertEqual(mocked.call_count, 1)
        for name in mocked.call_args.args[0]:
            self.assertFalse(Path(name).exists())

    def test_another_target_cannot_cover_a_successful_mutation(self):
        def build(packages):
            if len(packages) == 1:
                return CompletedProcess([], 0, "")
            first, second = packages
            return CompletedProcess([], 1, failure(first, " ".join(self.diagnostics)))

        with patch.object(check_proof, "build", side_effect=build), redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(AssertionError, self.diagnostics[1]):
                check_proof.check_batch(self.mutations)

    def test_unrecognized_log_rechecks_each_target(self):
        results = [CompletedProcess([], 1, "unknown output format")]
        results.extend(CompletedProcess([], 1, d) for d in self.diagnostics)
        with patch.object(check_proof, "build", side_effect=results) as mocked:
            with redirect_stdout(io.StringIO()):
                check_proof.check_batch(self.mutations)
        self.assertEqual([len(c.args[0]) for c in mocked.call_args_list], [2, 1, 1])

    def test_failure_without_expected_diagnostic_is_not_a_pass(self):
        with patch.object(check_proof, "build", return_value=CompletedProcess([], 1, "wrong error")):
            with self.assertRaisesRegex(AssertionError, "wrong error"):
                check_proof.check_batch(self.mutations[:1])

    def test_every_mutation_still_targets_distinct_source(self):
        # Also exercise the complete fixture list on CI without Rattle.
        seen = set()
        for module, original, replacement, diagnostic in check_proof.MUTATIONS:
            with self.subTest(module=module, replacement=replacement):
                path, changed = check_proof.mutate(module, original, replacement)
                self.assertNotEqual(changed, Path(check_proof.source_package(module), path).read_text())
                self.assertIn(replacement, changed)
                self.assertTrue(diagnostic)
                self.assertNotIn((path, changed), seen)
                seen.add((path, changed))

    def test_module_selection_batches_only_requested_mutations(self):
        with patch.object(check_proof, "check_batch") as run:
            check_proof.main(["--jobs", "3", "--modules", "decoding", "codec", "codec"])
        batches = [call.args[0] for call in run.call_args_list]
        self.assertTrue(all(1 <= len(batch) <= 3 for batch in batches))
        self.assertEqual([m for batch in batches for m in batch],
                         [m for m in check_proof.MUTATIONS if m[0] in ("codec", "decoding")])

    def test_unfiltered_run_includes_every_mutation(self):
        with patch.object(check_proof, "check_batch") as run:
            check_proof.main([])
        self.assertEqual([call.args[0] for call in run.call_args_list],
                         [[m] for m in check_proof.MUTATIONS])

    def test_module_typo_cannot_silently_skip_checks(self):
        with patch.object(check_proof, "check_batch") as run, redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as failure:
                check_proof.main(["--modules", "codec", "decodign"])
        self.assertEqual(failure.exception.code, 2)
        run.assert_not_called()
