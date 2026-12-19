import json
import unittest
from collections import Counter
from contextlib import redirect_stdout
from io import StringIO

from check_autobahn import BACKENDS, BASELINE, COUNT, GROUPS, IMAGE, compare, verdicts


class AutobahnTests(unittest.TestCase):
    def setUp(self):
        self.archive = json.loads(BASELINE.read_text())
        self.cases = self.archive["verdicts"]

    def test_pinned_matrix(self):
        self.assertEqual(self.archive["image"], IMAGE)
        self.assertEqual(self.archive["cases"], GROUPS)
        self.assertEqual(len(self.cases), COUNT)
        self.assertEqual(Counter(map(tuple, self.cases.values())), {
            ("OK", "OK"): 217, ("INFORMATIONAL", "INFORMATIONAL"): 3,
            ("NON-STRICT", "OK"): 1, ("OK", "WRONG CODE"): 1,
            ("FAILED", "FAILED"): 19, ("FAILED", "WRONG CODE"): 5,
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

    def test_close_regression_and_strict_improvement(self):
        changed = dict(self.cases)
        changed["1.1.1"] = ["OK", "WRONG CODE"]
        changed["5.3"] = ["OK", "OK"]
        with redirect_stdout(StringIO()):
            self.assertEqual(compare(changed, self.cases), ["1.1.1"])
