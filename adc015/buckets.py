from .snapshots import BOUNDARIES_MS


def increments(cumulative):
    if len(cumulative) != len(BOUNDARIES_MS):
        raise ValueError("bucket shape mismatch")
    previous = 0
    result = []
    for current in cumulative:
        result.append(current - previous)
        previous = current
    return tuple(result)


def violations(requests, latency_total_ms, cumulative):
    issues = []
    if requests < 0 or latency_total_ms < 0:
        issues.append("negative total")
    counts = increments(cumulative)
    if any(value < 0 for value in counts):
        issues.append("cumulative count decreased")
    if cumulative[-1] != requests:
        issues.append("last bucket differs from request total")
    return tuple(issues)
