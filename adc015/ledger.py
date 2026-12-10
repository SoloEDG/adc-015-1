"""Versioned node-window report ingestion for replayable diagnosis."""
from dataclasses import dataclass

from .snapshots import Snapshot, samples


@dataclass(frozen=True)
class ReportEvent:
    snapshot: Snapshot
    revision: int
    arrival: int

    @property
    def identity(self):
        return self.snapshot.node, self.snapshot.window


class Ledger:
    def __init__(self):
        self._active: dict[tuple[str, str], ReportEvent] = {}
        self._events: list[tuple[ReportEvent, str]] = []

    def ingest(self, event: ReportEvent) -> str:
        if event.revision < 1 or event.arrival < 0:
            raise ValueError("invalid report metadata")
        previous = self._active.get(event.identity)
        if previous is None or event.revision > previous.revision:
            result = "accepted"
            self._active[event.identity] = event
        elif event.revision < previous.revision:
            result = "stale"
        elif event.snapshot == previous.snapshot:
            result = "duplicate"
        else:
            raise ValueError("conflicting report revision")
        self._events.append((event, result))
        return result

    def rows(self):
        return tuple(self._active[key].snapshot for key in sorted(self._active))

    def history(self):
        return tuple(self._events)


def sample_trace():
    source = samples()
    events = [ReportEvent(row, 1, index) for index, row in enumerate(source)]
    events.append(ReportEvent(source[0], 1, len(events)))
    events.append(ReportEvent(source[1], 1, len(events)))
    events.append(ReportEvent(Snapshot(source[0].node, source[0].window, 11, 260,
                                       (2, 7, 10, 11)), 2, len(events)))
    return tuple(events)


def replay(events):
    ledger = Ledger()
    for event in sorted(events, key=lambda item: item.arrival):
        ledger.ingest(event)
    return ledger
