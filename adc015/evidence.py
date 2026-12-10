from dataclasses import asdict
from .diagnose import compare, select
from .buckets import violations


def report(rows, node=None, window=None):
    aggregate, issues = compare(rows, node, window)
    return {"selection": {"node": node, "window": window, "rows": len(select(rows, node, window))},
            "aggregate": asdict(aggregate),
            "violations": issues}


def verify_correction(rows, replacements):
    """Evaluate proposed corrected snapshots, including every held-out row supplied."""
    original = tuple(rows)
    replacements = tuple(replacements)
    proposed = {(row.node, row.window): row for row in replacements}
    if len(proposed) != len(replacements):
        raise ValueError("duplicate replacement identity")
    known = {(row.node, row.window) for row in original}
    if not proposed.keys() <= known:
        raise ValueError("replacement has unknown identity")
    corrected = tuple(proposed.get((row.node, row.window), row) for row in original)
    row_issues = {(row.node, row.window): violations(row.requests, row.latency_total_ms, row.cumulative)
                  for row in corrected}
    aggregate, aggregate_issues = compare(corrected)
    return {"accepted": not any(row_issues.values()) and not aggregate_issues,
            "row_violations": {str(key): issues for key, issues in row_issues.items() if issues},
            "aggregate_violations": aggregate_issues,
            "aggregate": asdict(aggregate)}


def verify_repair(rows, repair, expected=None):
    """Check a reusable correction against visible or evaluator-owned rows."""
    original = tuple(rows)
    corrected = tuple(repair(original))
    original_ids = tuple((row.node, row.window) for row in original)
    corrected_ids = tuple((row.node, row.window) for row in corrected)
    if len(set(original_ids)) != len(original_ids) or corrected_ids != original_ids:
        return {"accepted": False, "reason": "row identities or order changed"}
    result = verify_correction(original, corrected)
    if expected is not None:
        reference = tuple(expected)
        if tuple((row.node, row.window) for row in reference) != original_ids:
            raise ValueError("held-out reference identities do not match")
        result["accepted"] = result["accepted"] and corrected == reference
    return result
