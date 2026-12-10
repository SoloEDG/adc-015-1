import unittest

from adc015.ledger import Ledger, ReportEvent, replay
from adc015.snapshots import Snapshot


class LedgerTests(unittest.TestCase):
    def test_revisions_deduplicate_and_replay_by_arrival(self):
        first = Snapshot("n", "w", 2, 20, (1, 2, 2, 2))
        second = Snapshot("n", "w", 3, 40, (1, 2, 3, 3))
        events = (ReportEvent(second, 2, 2), ReportEvent(first, 1, 0),
                  ReportEvent(first, 1, 1), ReportEvent(first, 1, 3))
        ledger = replay(events)
        self.assertEqual(ledger.rows(), (second,))
        self.assertEqual(tuple(status for _, status in ledger.history()),
                         ("accepted", "duplicate", "accepted", "stale"))

    def test_conflicting_same_revision_is_rejected(self):
        ledger = Ledger()
        ledger.ingest(ReportEvent(Snapshot("a", "w", 1, 5, (1, 1, 1, 1)), 1, 0))
        with self.assertRaises(ValueError):
            ledger.ingest(ReportEvent(Snapshot("a", "w", 2, 5, (1, 2, 2, 2)), 1, 1))


if __name__ == "__main__":
    unittest.main()
