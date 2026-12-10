import unittest

from adc015.ledger import ReportEvent
from adc015.provenance import RequestRecord
from adc015.timeline import RequestEvent, Timeline


class TimelineTest(unittest.TestCase):
    def test_report_stays_published_after_request_changes_window(self):
        timeline = Timeline(300_000)
        before = RequestRecord("r", "n", "ignored", 299_999, 300_001, 25)
        after = RequestRecord("r", "n", "ignored", 300_000, 300_002, 25)
        timeline.ingest_request(RequestEvent(before, 1, 1))
        timeline.ingest_report(ReportEvent(timeline.expected_rows()[0], 1, 2))
        self.assertEqual(timeline.differences()["differences"], {})
        timeline.ingest_request(RequestEvent(after, 2, 3))
        self.assertEqual(len(timeline.differences()["differences"]), 2)

    def test_conflicting_revision_is_rejected(self):
        timeline = Timeline(300_000)
        left = RequestRecord("r", "n", "ignored", 0, 0, 5)
        right = RequestRecord("r", "n", "ignored", 0, 0, 10)
        self.assertEqual(timeline.ingest_request(RequestEvent(left, 1, 1)), "accepted")
        with self.assertRaises(ValueError):
            timeline.ingest_request(RequestEvent(right, 1, 2))
