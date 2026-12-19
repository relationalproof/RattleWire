import json
import unittest
from collections import Counter
from contextlib import redirect_stdout
from io import StringIO

from check_autobahn import BACKENDS, BASELINE, COUNT, GROUPS, IMAGE, compare, repetitions, verdicts


class AutobahnTests(unittest.TestCase):
    def setUp(self):
        self.archive = json.loads(BASELINE.read_text())
        self.cases = self.archive["verdicts"]

    def test_pinned_matrix(self):
        self.assertEqual(self.archive["image"], IMAGE)
        self.assertEqual(self.archive["cases"], GROUPS)
        self.assertEqual(len(self.cases), COUNT)
        self.assertEqual(Counter(map(tuple, self.cases.values())), {
            ("OK", "OK"): 243, ("INFORMATIONAL", "INFORMATIONAL"): 3,
        })

    def test_missing_backend_case_or_changed_id(self):
        rows = {k: dict(behavior=v[0], behaviorClose=v[1]) for k, v in self.cases.items()}
        reports = {name: rows.copy() for name in BACKENDS}
        self.assertEqual(verdicts(reports)["native"], self.cases)
        with self.assertRaises(ValueError):
            verdicts({"native": rows})
        del reports["uring"]["1.1.1"]
        with self.assertRaises(ValueError):
            verdicts(reports)
        reports["uring"]["extra"] = rows["1.1.1"]
        with self.assertRaises(ValueError):
            verdicts(reports)
        with self.assertRaises(ValueError):
            compare({}, self.cases)

    def test_named_capacity_runs_require_the_same_complete_case_set(self):
        agents = ["native-8192", "native-8208", "native-8256"]
        ok = dict(behavior="OK", behaviorClose="OK")
        reports = {agent: {"3.4": ok} for agent in agents}
        self.assertEqual(set(verdicts(reports, agents, 1)), set(agents))
        reports[agents[0]] = {"3.5": ok}
        with self.assertRaises(ValueError):
            verdicts(reports, agents, 1)
        with self.assertRaises(ValueError):
            verdicts({}, [], 1)

    def test_repeated_case_keeps_every_verdict(self):
        agents = [name for backend in BACKENDS for name in repetitions(backend, 3)]
        self.assertEqual(len(set(agents)), 9)
        reports = {name: {"3.4": dict(behavior="OK", behaviorClose="OK")} for name in agents}
        reports["uring-2"]["3.4"]["behavior"] = "NON-STRICT"
        results = verdicts(reports, agents, 1)
        with redirect_stdout(StringIO()):
            self.assertEqual(compare(results["uring-2"], {"3.4": self.cases["3.4"]}), ["3.4"])
        del reports["uring-2"]
        with self.assertRaises(ValueError):
            verdicts(reports, agents, 1)

    def test_close_regression_and_strict_improvement(self):
        changed = dict(self.cases)
        changed["1.1.1"] = ["OK", "WRONG CODE"]
        previous = dict(self.cases)
        previous["1.1.6"] = ["FAILED", "FAILED"]
        with redirect_stdout(StringIO()):
            self.assertEqual(compare(changed, previous), ["1.1.1"])
