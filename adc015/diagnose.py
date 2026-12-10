from .aggregate import merge
from .buckets import violations


def select(rows, node=None, window=None):
    return tuple(row for row in rows
                 if (node is None or row.node == node) and
                    (window is None or row.window == window))


def compare(rows, node=None, window=None):
    subset = select(rows, node, window)
    aggregate = merge(subset)
    return aggregate, violations(aggregate.requests, aggregate.latency_total_ms,
                                 aggregate.cumulative)
