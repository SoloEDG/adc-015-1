import unittest
from adc015.diagnose import compare
from adc015.evidence import report, verify_correction
from adc015.snapshots import Snapshot, samples


class DiagnoseTests(unittest.TestCase):
    def test_default_summary_is_aggregated(self):
        aggregate, issues = compare(samples())
        self.assertEqual(aggregate.requests, 51)
        self.assertEqual(aggregate.cumulative[-1], 51)
        self.assertEqual(issues, ())

    def test_filter_keeps_window_identity(self):
        rows = (Snapshot("a", "early", 2, 20, (1, 2, 2, 2)),
                Snapshot("a", "late", 3, 40, (1, 2, 3, 3)),
                Snapshot("b", "late", 4, 50, (2, 3, 4, 4)))
        selected, issues = compare(rows, node="a", window="late")
        self.assertEqual(selected.requests, 3)
        self.assertEqual(issues, ())

    def test_held_out_invariants(self):
        held_out = (Snapshot("a", "later", 5, 45, (1, 3, 5, 5)),
                    Snapshot("b", "later", 4, 50, (1, 3, 2, 4)))
        self.assertEqual(compare(held_out)[1], ())
        self.assertIn("cumulative count decreased", compare(held_out, node="b")[1])
        self.assertEqual(report(held_out, node="a")["violations"], ())
        repaired = Snapshot("b", "later", 4, 50, (1, 2, 3, 4))
        self.assertTrue(verify_correction(held_out, (repaired,))["accepted"])


if __name__ == "__main__":
    unittest.main()
