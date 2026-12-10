"""Two-source event timeline for published reports and request observations."""
from dataclasses import dataclass

from .event_windows import event_time_rows
from .ledger import Ledger, ReportEvent
from .provenance import RequestRecord, reconcile


@dataclass(frozen=True)
class RequestEvent:
    record: RequestRecord
    revision: int
    arrival: int


class Timeline:
    def __init__(self, span_ms: int):
        if span_ms <= 0:
            raise ValueError("span must be positive")
        self.span_ms = span_ms
        self.requests: dict[str, RequestEvent] = {}
        self.reports = Ledger()

    def ingest_request(self, event: RequestEvent) -> str:
        if event.revision < 1 or event.arrival < 0:
            raise ValueError("invalid request revision")
        previous = self.requests.get(event.record.request_id)
        if previous is None or event.revision > previous.revision:
            self.requests[event.record.request_id] = event
            return "accepted"
        if event.revision < previous.revision:
            return "stale"
        if event.record == previous.record:
            return "duplicate"
        raise ValueError("conflicting request revision")

    def ingest_report(self, event: ReportEvent) -> str:
        return self.reports.ingest(event)

    def expected_rows(self):
        records = tuple(event.record for event in self.requests.values())
        return event_time_rows(records, self.span_ms)

    def differences(self):
        records = tuple(event.record for event in self.requests.values())
        projected = tuple(RequestRecord(record.request_id, record.node,
                                        str(record.event_ms // self.span_ms),
                                        record.event_ms, record.arrival_ms,
                                        record.latency_ms)
                          for record in records)
        return reconcile(self.reports.rows(), projected)
