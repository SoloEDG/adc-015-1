from dataclasses import dataclass
from .snapshots import BOUNDARIES_MS


@dataclass(frozen=True)
class Aggregate:
    requests: int
    latency_total_ms: int
    boundaries_ms: tuple[int, ...]
    cumulative: tuple[int, ...]


def merge(rows):
    rows = tuple(rows)
    return Aggregate(sum(row.requests for row in rows),
                     sum(row.latency_total_ms for row in rows),
                     BOUNDARIES_MS,
                     tuple(sum(row.cumulative[i] for row in rows)
                           for i in range(len(BOUNDARIES_MS))))
