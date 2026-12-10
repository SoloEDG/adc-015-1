"""Request observations and independently reconstructed node-window reports."""
from dataclasses import asdict, dataclass, replace
from random import Random

from .snapshots import BOUNDARIES_MS, Snapshot


@dataclass(frozen=True)
class RequestRecord:
    request_id: str
    node: str
    window: str
    event_ms: int
    arrival_ms: int
    latency_ms: int


def materialize(records):
    grouped: dict[tuple[str, str], list[RequestRecord]] = {}
    for record in records:
        if record.latency_ms < 0 or record.latency_ms > BOUNDARIES_MS[-1]:
            raise ValueError("latency outside bucket range")
        grouped.setdefault((record.node, record.window), []).append(record)
    rows = []
    for (node, window), group in sorted(grouped.items()):
        rows.append(Snapshot(node, window, len(group),
                             sum(item.latency_ms for item in group),
                             tuple(sum(item.latency_ms <= edge for item in group)
                                   for edge in BOUNDARIES_MS)))
    return tuple(rows)


def reconcile(published, records):
    published = tuple(published)
    records = tuple(records)
    seen = set()
    duplicates = set()
    for record in records:
        if record.request_id in seen:
            duplicates.add(record.request_id)
        seen.add(record.request_id)
    reference = {(row.node, row.window): row for row in materialize(records)}
    published_by_id = {(row.node, row.window): row for row in published}
    if len(published_by_id) != len(published):
        raise ValueError("duplicate published node-window identity")
    differences = {}
    for identity in sorted(reference.keys() | published_by_id.keys()):
        left = published_by_id.get(identity)
        right = reference.get(identity)
        if left != right:
            differences[str(identity)] = {
                "published": asdict(left) if left else None,
                "from_requests": asdict(right) if right else None}
    return {"duplicate_request_ids": tuple(sorted(duplicates)), "differences": differences}


def sample_records():
    rows = []
    sequence = 0
    for window_index, window in enumerate(("09:00", "09:05")):
        for node_index, node in enumerate(("north", "south", "west")):
            for index in range(8 + node_index + window_index):
                latency = (5, 18, 42, 120)[(index + node_index) % 4]
                rows.append(RequestRecord(f"req-{sequence}", node, window,
                                          window_index * 300000 + index * 1000,
                                          window_index * 300000 + index * 1000 + 2,
                                          latency))
                sequence += 1
    return tuple(rows)


def sample_published():
    rows = list(materialize(sample_records()))
    candidates = [(index, bucket) for index, row in enumerate(rows)
                  for bucket in range(len(row.cumulative) - 1)
                  if row.cumulative[bucket] + 1 <= row.cumulative[bucket + 1]]
    target, bucket = Random(941).choice(candidates)
    row = rows[target]
    changed = list(row.cumulative)
    changed[bucket] += 1
    rows[target] = replace(row, cumulative=tuple(changed))
    return tuple(rows)
