import unittest

from adc015.event_windows import event_time_rows
from adc015.provenance import RequestRecord


class EventWindowTest(unittest.TestCase):
    def test_late_arrival_stays_in_event_window(self):
        records = (
            RequestRecord("a", "n", "advertised", 299_999, 301_000, 5),
            RequestRecord("b", "n", "advertised", 300_000, 300_001, 25),
        )
        rows = event_time_rows(records, 300_000)
        self.assertEqual(tuple(row.window for row in rows), ("0", "1"))
        self.assertEqual(tuple(row.requests for row in rows), (1, 1))

    def test_invalid_span_is_rejected(self):
        with self.assertRaises(ValueError):
            event_time_rows((), 0)
