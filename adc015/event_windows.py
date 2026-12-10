"""Event-time projection for the request-level statistics reference."""
from dataclasses import replace

from .provenance import RequestRecord, materialize


def event_time_rows(records: tuple[RequestRecord, ...], span_ms: int):
    if span_ms <= 0:
        raise ValueError("window span must be positive")
    if any(record.event_ms < 0 or record.arrival_ms < 0 for record in records):
        raise ValueError("timestamps must be nonnegative")
    projected = tuple(replace(record, window=str(record.event_ms // span_ms))
                      for record in records)
    return materialize(projected)
