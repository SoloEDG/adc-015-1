from dataclasses import dataclass

BOUNDARIES_MS = (10, 30, 100, 1000)


@dataclass(frozen=True)
class Snapshot:
    node: str
    window: str
    requests: int
    latency_total_ms: int
    cumulative: tuple[int, ...]


def samples():
    return (
        Snapshot("north", "09:00", 10, 230, (2, 7, 9, 10)),
        Snapshot("south", "09:00", 8, 310, (1, 4, 7, 8)),
        Snapshot("west", "09:00", 6, 120, (2, 5, 6, 6)),
        Snapshot("north", "09:05", 11, 270, (3, 7, 10, 11)),
        Snapshot("south", "09:05", 9, 390, (1, 6, 5, 9)),
        Snapshot("west", "09:05", 7, 150, (2, 5, 6, 7)),
    )
