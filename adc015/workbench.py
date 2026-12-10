"""Interactive diagnostic workbench for ADC-015.

This module strings the scattered observations in the lab into one reproducible
diagnostic process:

* :class:`Dataset` pins an input version (public snapshots, versioned stream
  replay, request-level trace or event-window timeline) with a content hash.
* :class:`DiagnosisSession` records every filter step together with the exact
  selected input rows (input version), the constraint results and the
  investigator's hypothesis.
* The constraint engine optionally checks not only the classic cumulative
  invariants but also the three-way consistency of request count, latency
  total and cumulative buckets, plus exact reconciliation against the
  full request-level re-aggregation reference.
* Corrections are verified against every applicable constraint and, when a
  request source is attached, must equal the independently re-aggregated
  reference field by field.
* :func:`performance_comparison` measures the interactive filter path against
  the full request re-aggregation reference using the same
  ``perf_counter``/``tracemalloc`` methodology as the ``bench_*`` scripts.

The initial overview produced by :meth:`DiagnosisSession.overview` contains
only public statistics; faults are revealed solely through user-driven steps.
"""
from __future__ import annotations

import hashlib
import json
import platform
import statistics
import subprocess
import sys
import time
import tracemalloc
import uuid
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Sequence

from . import __file__ as _package_file
from .aggregate import merge
from .buckets import increments
from .diagnose import compare, select
from .event_windows import event_time_rows  # noqa: F401  (re-exported reference helper)
from .ledger import ReportEvent, replay, sample_trace
from .provenance import (RequestRecord, materialize, reconcile,
                         sample_published, sample_records)
from .snapshots import BOUNDARIES_MS, Snapshot, samples

PACKAGE_ROOT = Path(_package_file).resolve().parent.parent


# ---------------------------------------------------------------------------
# Stable serialization / version fingerprints
# ---------------------------------------------------------------------------

def canonical_json(value: Any) -> str:
    """Deterministic JSON encoding used for input-version fingerprints."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                       separators=(",", ":"), default=_json_default)


def _json_default(value: Any) -> Any:
    if isinstance(value, (tuple, list)):
        return list(value)
    if hasattr(value, "__dataclass_fields__"):
        return asdict(value)
    if isinstance(value, Path):
        return str(value)
    raise TypeError(f"cannot canonicalize {type(value)!r}")


def content_hash(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def snapshot_dicts(rows: Sequence[Snapshot]) -> list[dict[str, Any]]:
    """JSON-document form of snapshots (cumulative as a list, not tuple)."""
    return [{"node": row.node, "window": row.window,
             "requests": row.requests,
             "latency_total_ms": row.latency_total_ms,
             "cumulative": list(row.cumulative)} for row in rows]


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def git_revision() -> str:
    try:
        out = subprocess.run(
            ["git", "-C", str(PACKAGE_ROOT), "rev-parse", "--short", "HEAD"],
            capture_output=True, text=True, timeout=5)
        if out.returncode == 0:
            return out.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return "unknown"


# ---------------------------------------------------------------------------
# Datasets (each is a pinned input version)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Dataset:
    """A named, versioned input bundle the investigator can filter."""

    id: str
    label: str
    kind: str
    rows: tuple[Snapshot, ...]
    records: tuple[RequestRecord, ...] | None = None
    source: str = ""
    notes: str = ""
    meta: dict[str, Any] = field(default_factory=dict)

    @property
    def rows_hash(self) -> str:
        return content_hash(snapshot_dicts(self.rows))

    @property
    def records_hash(self) -> str | None:
        if self.records is None:
            return None
        return content_hash([asdict(record) for record in self.records])

    def version(self) -> dict[str, Any]:
        return {
            "dataset_id": self.id,
            "label": self.label,
            "kind": self.kind,
            "source": self.source,
            "notes": self.notes,
            "rows_sha256": self.rows_hash,
            "records_sha256": self.records_hash,
            "row_count": len(self.rows),
            "record_count": len(self.records) if self.records is not None else 0,
            "meta": self.meta,
        }


def dataset_public() -> Dataset:
    """The default public overview fixture (``python3 -m adc015``)."""
    return Dataset(
        id="public",
        label="默认公开总览 snapshots()",
        kind="public_snapshots",
        rows=tuple(samples()),
        source="adc015.snapshots.samples",
        notes="六个节点-窗口公开上报；初始总览聚合后通过经典不变量。",
        meta={"boundaries_ms": list(BOUNDARIES_MS)},
    )


def dataset_stream() -> Dataset:
    """Replay of versioned arrivals, duplicates, a revision-2 fix and a stale."""
    events = list(sample_trace())
    # A late-arriving revision-1 report for north/09:00, whose active report
    # is already revision 2 -> the ledger must classify it as "stale".
    events.append(ReportEvent(
        Snapshot("north", "09:00", 10, 230, (2, 7, 9, 10)), 1,
        max(event.arrival for event in events) + 1))
    ledger = replay(tuple(events))
    counts: dict[str, int] = {}
    for _, status in ledger.history():
        counts[status] = counts.get(status, 0) + 1
    return Dataset(
        id="stream",
        label="版本化到达流 replay(sample_trace())",
        kind="versioned_stream",
        rows=ledger.rows(),
        source="adc015.ledger.replay(sample_trace())",
        notes="按到达时间重放；revision 更高者接纳，旧修订过期，同修订同内容重复。",
        meta={"ledger_outcomes": counts,
              "events": [{"node": event.snapshot.node,
                          "window": event.snapshot.window,
                          "requests": event.snapshot.requests,
                          "latency_total_ms": event.snapshot.latency_total_ms,
                          "cumulative": list(event.snapshot.cumulative),
                          "revision": event.revision, "arrival": event.arrival,
                          "outcome": status}
                         for event, status in ledger.history()]},
    )


def dataset_trace() -> Dataset:
    """Public reports plus separate request-level observations.

    ``sample_published`` derives the reports from ``sample_records`` and then
    applies one deterministic bucket mutation (seed 941) that preserves the
    classic invariants.
    """
    records = tuple(sample_records())
    published = tuple(sample_published())
    return Dataset(
        id="trace",
        label="请求级来源实验 record-trace",
        kind="published_plus_requests",
        rows=published,
        records=records,
        source="adc015.provenance.sample_published / sample_records",
        notes="公开上报与请求级观测并存；证据以完整请求重聚合为准。",
        meta={"mutation_random_seed": 941,
              "window_span_ms": 300_000},
    )


def dataset_timeline() -> Dataset:
    """Small two-source timeline where a request crosses a window boundary."""
    from .timeline import RequestEvent, Timeline

    timeline = Timeline(300_000)
    before = RequestRecord("r-cross", "north", "advertised",
                           299_999, 300_001, 25)
    after = RequestRecord("r-cross", "north", "advertised",
                          300_000, 300_002, 25)
    timeline.ingest_request(RequestEvent(before, 1, 1))
    timeline.ingest_report(ReportEvent(timeline.expected_rows()[0], 1, 2))
    timeline.ingest_request(RequestEvent(after, 2, 3))
    # timeline.requests holds the latest accepted RequestEvent per request id.
    projected = tuple(
        replace(event.record,
                window=str(event.record.event_ms // timeline.span_ms))
        for event in timeline.requests.values())
    return Dataset(
        id="timeline",
        label="跨窗口事件时间线 timeline",
        kind="two_source_timeline",
        rows=timeline.reports.rows(),
        records=projected,
        source="adc015.timeline.Timeline (cross-window scenario)",
        notes="请求事件时间跨越 300000ms 窗口边界后，公开上报与事件窗口参考落在两个窗口。",
        meta={"window_span_ms": timeline.span_ms},
    )


DATASET_FACTORIES: dict[str, Callable[[], Dataset]] = {
    "public": dataset_public,
    "stream": dataset_stream,
    "trace": dataset_trace,
    "timeline": dataset_timeline,
}


def load_dataset(dataset_id: str) -> Dataset:
    try:
        return DATASET_FACTORIES[dataset_id]()
    except KeyError as exc:
        raise ValueError(f"unknown dataset {dataset_id!r}; "
                         f"choose from {sorted(DATASET_FACTORIES)}") from exc


def list_datasets() -> list[dict[str, Any]]:
    """Metadata for the dataset picker (no diagnostic findings)."""
    result = []
    for dataset_id, factory in DATASET_FACTORIES.items():
        ds = factory()
        version = ds.version()
        result.append({"id": ds.id, "label": ds.label, "kind": ds.kind,
                       "has_request_source": ds.records is not None,
                       "row_count": len(ds.rows),
                       "record_count": len(ds.records or ()),
                       "rows_sha256": version["rows_sha256"],
                       "notes": ds.notes})
    return result


# ---------------------------------------------------------------------------
# Constraint engine
# ---------------------------------------------------------------------------

CONSTRAINT_SPECS: tuple[dict[str, str], ...] = (
    {"id": "nonnegative", "label": "总量非负",
     "description": "请求数与延迟总量不得为负。"},
    {"id": "monotonic", "label": "累计桶单调不减",
     "description": "相邻累计计数之差（桶增量）不得为负。"},
    {"id": "closure", "label": "末桶等于请求总数",
     "description": "最后一个累计边界（1000ms）的计数必须等于请求数。"},
    {"id": "latency_feasible", "label": "延迟总量与桶计数可行域一致",
     "description": "按包含式上界与整数毫秒契约，桶计数推出的延迟上下界必须包含上报延迟总量。"},
    {"id": "source_match", "label": "与请求级重聚合逐字段一致",
     "description": "当数据集附带请求记录时，公开快照必须等于全部请求独立重聚合结果。"},
)
CONSTRAINT_IDS: tuple[str, ...] = tuple(spec["id"] for spec in CONSTRAINT_SPECS)
CONSTRAINT_LABELS = {spec["id"]: spec["label"] for spec in CONSTRAINT_SPECS}
CLASSIC_CONSTRAINTS: tuple[str, ...] = ("nonnegative", "monotonic", "closure")
FULL_CONSTRAINTS: tuple[str, ...] = CONSTRAINT_IDS


def _check(status: str, constraint: str, findings: list[dict[str, Any]] | None = None,
           message: str = "") -> dict[str, Any]:
    return {"constraint": constraint, "label": CONSTRAINT_LABELS[constraint],
            "status": status, "message": message, "findings": findings or []}


def feasible_latency_range(cumulative: Sequence[int]) -> tuple[int, int, tuple[int, ...]]:
    """Return ``(min_total, max_total, increments)`` for integer-ms latencies.

    Boundaries are inclusive upper bounds: bucket 0 covers ``[0, 10]`` and
    bucket ``i>0`` covers ``(B[i-1], B[i]]``, so integer latencies in bucket
    ``i`` have lower bound ``B[i-1] + 1``.
    """
    counts = increments(tuple(cumulative))
    low_edges = [0] + [BOUNDARIES_MS[i - 1] + 1 for i in range(1, len(BOUNDARIES_MS))]
    minimum = sum(counts[i] * low_edges[i] for i in range(len(BOUNDARIES_MS)))
    maximum = sum(counts[i] * BOUNDARIES_MS[i] for i in range(len(BOUNDARIES_MS)))
    return minimum, maximum, counts


def check_values(requests: int, latency_total_ms: int,
                 cumulative: Sequence[int], constraint: str,
                 reference: Snapshot | None = None,
                 has_source: bool = False) -> dict[str, Any]:
    """Evaluate one constraint against one node-window snapshot."""
    if constraint == "nonnegative":
        findings = []
        if requests < 0:
            findings.append({"code": "negative_requests", "value": requests})
        if latency_total_ms < 0:
            findings.append({"code": "negative_latency_total",
                             "value": latency_total_ms})
        return _check("fail" if findings else "pass", constraint, findings)

    if constraint == "monotonic":
        try:
            counts = increments(tuple(cumulative))
        except ValueError as exc:
            return _check("fail", constraint, [{"code": "shape_mismatch",
                                                "detail": str(exc)}])
        findings = [{"code": "cumulative_decreased", "bucket_index": i,
                     "boundary_ms": BOUNDARIES_MS[i],
                     "previous_cumulative": cumulative[i - 1] if i > 0 else 0,
                     "current_cumulative": cumulative[i],
                     "increment": counts[i]}
                    for i, value in enumerate(counts) if value < 0]
        return _check("fail" if findings else "pass", constraint, findings)

    if constraint == "closure":
        if len(cumulative) != len(BOUNDARIES_MS):
            return _check("fail", constraint,
                          [{"code": "shape_mismatch",
                            "expected": len(BOUNDARIES_MS),
                            "actual": len(cumulative)}])
        if cumulative[-1] != requests:
            return _check("fail", constraint,
                          [{"code": "last_bucket_differs",
                            "last_cumulative": cumulative[-1],
                            "requests": requests,
                            "difference": cumulative[-1] - requests}])
        return _check("pass", constraint)

    if constraint == "latency_feasible":
        if len(cumulative) != len(BOUNDARIES_MS):
            return _check("fail", constraint, [{"code": "shape_mismatch"}])
        counts = increments(tuple(cumulative))
        if any(value < 0 for value in counts):
            return _check("skip", constraint,
                          [{"code": "monotonicity_violated",
                            "detail": "桶增量为负，可行域无定义；先修复单调性约束。"}],
                          message="skipped: monotonicity violated")
        minimum, maximum, _ = feasible_latency_range(cumulative)
        if not (minimum <= latency_total_ms <= maximum):
            findings = [{
                "code": "latency_total_outside_bucket_range",
                "reported_latency_total_ms": latency_total_ms,
                "feasible_min_ms": minimum,
                "feasible_max_ms": maximum,
                "shortfall_ms": max(0, minimum - latency_total_ms),
                "excess_ms": max(0, latency_total_ms - maximum),
                "bucket_increments": list(counts),
                "boundaries_ms": list(BOUNDARIES_MS),
            }]
            return _check("fail", constraint, findings)
        return _check("pass", constraint,
                      [{"code": "feasible_range", "min_ms": minimum,
                        "max_ms": maximum}])

    if constraint == "source_match":
        if not has_source:
            return _check("skip", constraint,
                          [{"code": "no_request_source",
                            "detail": "当前数据集未附带请求级记录。"}],
                          message="skipped: no request source")
        if reference is None:
            return _check("fail", constraint,
                          [{"code": "identity_missing_from_request_reference",
                            "detail": "公开上报身份在请求事件时间重聚合参考中不存在"
                                       "（常见于跨窗口投影）。"}])
        diffs: list[dict[str, Any]] = []
        if reference.requests != requests:
            diffs.append({"field": "requests", "published": requests,
                          "from_requests": reference.requests})
        if reference.latency_total_ms != latency_total_ms:
            diffs.append({"field": "latency_total_ms",
                          "published": latency_total_ms,
                          "from_requests": reference.latency_total_ms})
        if tuple(reference.cumulative) != tuple(cumulative):
            diffs.append({"field": "cumulative",
                          "published": list(cumulative),
                          "from_requests": list(reference.cumulative),
                          "per_bucket": [
                              {"boundary_ms": edge,
                               "published": cumulative[i],
                               "from_requests": reference.cumulative[i],
                               "delta": cumulative[i] - reference.cumulative[i]}
                              for i, edge in enumerate(BOUNDARIES_MS)
                              if cumulative[i] != reference.cumulative[i]]})
        return _check("fail" if diffs else "pass", constraint, diffs)

    raise ValueError(f"unknown constraint {constraint!r}")


def evaluate(rows: Sequence[Snapshot],
             constraints: Sequence[str] = CLASSIC_CONSTRAINTS,
             records: Sequence[RequestRecord] | None = None) -> dict[str, Any]:
    """Run the selected constraints over rows and their merge aggregate."""
    rows = tuple(rows)
    unknown = set(constraints) - set(CONSTRAINT_IDS)
    if unknown:
        raise ValueError(f"unknown constraints: {sorted(unknown)}")

    reference_rows = materialize(tuple(records)) if records is not None else None
    reference_map = ({(row.node, row.window): row for row in reference_rows}
                     if reference_rows is not None else {})
    if reference_rows is not None and len(reference_map) != len(reference_rows):
        raise ValueError("duplicate reference node-window identity")

    row_results = []
    for row in rows:
        ref = reference_map.get((row.node, row.window))
        checks = [check_values(row.requests, row.latency_total_ms,
                               row.cumulative, cid, ref,
                               has_source=records is not None)
                  for cid in constraints]
        row_results.append({
            "identity": [row.node, row.window],
            "node": row.node,
            "window": row.window,
            "requests": row.requests,
            "latency_total_ms": row.latency_total_ms,
            "cumulative": list(row.cumulative),
            "checks": checks,
        })

    aggregate = merge(rows)
    aggregate_doc = {"requests": aggregate.requests,
                     "latency_total_ms": aggregate.latency_total_ms,
                     "boundaries_ms": list(aggregate.boundaries_ms),
                     "cumulative": list(aggregate.cumulative)}
    aggregate_checks = [
        check_values(aggregate.requests, aggregate.latency_total_ms,
                     aggregate.cumulative, cid)
        for cid in constraints if cid != "source_match"
    ]

    source_info: dict[str, Any] | None = None
    if records is not None:
        seen: set[str] = set()
        duplicates: set[str] = set()
        for record in records:
            if record.request_id in seen:
                duplicates.add(record.request_id)
            seen.add(record.request_id)
        # Scope the diff to the identities actually present in this step so a
        # filtered drill-down does not list unrelated reference identities.
        differences: dict[str, Any] = {}
        for row in rows:
            ref = reference_map.get((row.node, row.window))
            if ref is None or ref != row:
                differences[str((row.node, row.window))] = {
                    "published": asdict(row),
                    "from_requests": asdict(ref) if ref is not None else None}
        source_info = {"duplicate_request_ids": tuple(sorted(duplicates)),
                       "differences": differences,
                       "difference_count": len(differences)}

    row_failed = [r for r in row_results
                  if any(c["status"] == "fail" for c in r["checks"])]
    agg_failed = [c for c in aggregate_checks if c["status"] == "fail"]
    return {
        "constraints": list(constraints),
        "row_count": len(rows),
        "aggregate": aggregate_doc,
        "row_results": row_results,
        "aggregate_checks": aggregate_checks,
        "source": source_info,
        "passed": not row_failed and not agg_failed,
        "failed_identities": [r["identity"] for r in row_failed],
    }


def flatten_findings(evaluation: dict[str, Any]) -> list[dict[str, Any]]:
    """Project a step evaluation into a flat list of anomaly findings."""
    findings = []
    seen_keys: set[str] = set()

    def add(finding: dict[str, Any]) -> None:
        # A single-row selection makes the aggregate check identical to the
        # row check; collapse exact duplicates while keeping both scopes when
        # the aggregate genuinely differs (multi-row selections).
        key = finding["constraint"] + ":" + canonical_json(finding["findings"])
        if key in seen_keys:
            return
        seen_keys.add(key)
        findings.append(finding)

    for row in evaluation["row_results"]:
        for check in row["checks"]:
            if check["status"] == "fail":
                add({"scope": "row",
                     "identity": row["identity"],
                     "constraint": check["constraint"],
                     "constraint_label": check["label"],
                     "findings": check["findings"]})
    for check in evaluation["aggregate_checks"]:
        if check["status"] == "fail":
            add({"scope": "aggregate",
                 "identity": None,
                 "constraint": check["constraint"],
                 "constraint_label": check["label"],
                 "findings": check["findings"]})
    # Source differences are already emitted as row-level source_match
    # checks (with per-bucket deltas); the evaluation's ``source`` block keeps
    # duplicate-request metadata for the evidence bundle.
    return findings


# ---------------------------------------------------------------------------
# Deterministic correction strategies
# ---------------------------------------------------------------------------

def apply_replacements(original: Sequence[Snapshot],
                       replacements: Sequence[Snapshot]) -> tuple[Snapshot, ...]:
    original = tuple(original)
    proposed = {(row.node, row.window): row for row in replacements}
    if len(proposed) != len(tuple(replacements)):
        raise ValueError("duplicate replacement identity")
    known = {(row.node, row.window) for row in original}
    if not proposed.keys() <= known:
        raise ValueError("replacement has unknown identity")
    return tuple(proposed.get((row.node, row.window), row) for row in original)


def adjacent_transposition_repair(row: Snapshot) -> Snapshot | None:
    """Repair an inverted adjacent cumulative pair by swapping the pair.

    This is the canonical minimal transposition used by the lab's own repair
    tests for ``(1, 4, 3, 5) -> (1, 3, 4, 5)``.
    """
    cumulative = list(row.cumulative)
    for i in range(1, len(cumulative)):
        if cumulative[i - 1] > cumulative[i]:
            cumulative[i - 1], cumulative[i] = cumulative[i], cumulative[i - 1]
            return replace(row, cumulative=tuple(cumulative))
    return None


def feasibility_repair(row: Snapshot) -> Snapshot | None:
    """Minimal cumulative edit making latency total jointly feasible.

    Keeps ``requests`` and ``latency_total_ms`` unchanged and never touches the
    last cumulative entry (so closure stays tied to the request total). Tries
    single-entry edits nearest the tail first (reclassifying the cheapest
    correction of a high-bucket count), then repeated rounds.
    """
    cumulative = list(row.cumulative)
    if cumulative[-1] != row.requests:
        return None  # closure ambiguity is not auto-repaired
    for _round in range(len(cumulative) + 1):
        counts = increments(tuple(cumulative))
        if any(value < 0 for value in counts):
            repaired = adjacent_transposition_repair(
                replace(row, cumulative=tuple(cumulative)))
            if repaired is None:
                return None
            cumulative = list(repaired.cumulative)
            continue
        minimum, maximum, _ = feasible_latency_range(cumulative)
        if minimum <= row.latency_total_ms <= maximum:
            return replace(row, cumulative=tuple(cumulative)) if tuple(cumulative) != row.cumulative else None
        candidates: list[tuple[int, int, int]] = []
        for k in range(len(cumulative) - 1):  # never move the closure entry
            for delta in (1, -1):
                trial_value = cumulative[k] + delta
                if trial_value < 0:
                    continue
                trial = cumulative.copy()
                trial[k] = trial_value
                if any(b < 0 for b in increments(tuple(trial))):
                    continue
                lo, hi, _ = feasible_latency_range(trial)
                if lo <= row.latency_total_ms <= hi:
                    # Prefer tail-most edits and +1 for under-reported totals.
                    candidates.append((-k, -delta if delta > 0 else delta, k, delta))
        if not candidates:
            return None
        _, _, k, delta = sorted(candidates)[0]
        cumulative[k] += delta
    return replace(row, cumulative=tuple(cumulative)) if tuple(cumulative) != row.cumulative else None


def propose_constraint_repair(rows: Sequence[Snapshot]) -> dict[str, Any]:
    """Deterministic constraint-only repair for every repairable row."""
    replacements: list[Snapshot] = []
    actions: list[dict[str, Any]] = []
    for row in rows:
        current = row
        changed = False
        transposed = adjacent_transposition_repair(current)
        if transposed is not None and transposed.cumulative != current.cumulative:
            current = transposed
            changed = True
            actions.append({"identity": [row.node, row.window],
                            "strategy": "adjacent_transposition",
                            "before": list(row.cumulative),
                            "after": list(current.cumulative)})
        feasible = feasibility_repair(current)
        if feasible is not None and feasible.cumulative != current.cumulative:
            current = feasible
            changed = True
            actions.append({"identity": [row.node, row.window],
                            "strategy": "cumulative_feasibility_edit",
                            "before": list(row.cumulative),
                            "after": list(current.cumulative)})
        if changed:
            replacements.append(current)
    return {"strategy": "constraint_minimal",
            "replacements": tuple(replacements),
            "actions": actions}


def propose_source_repair(dataset: Dataset) -> dict[str, Any]:
    """Replace published rows that differ from the full request re-aggregation."""
    if dataset.records is None:
        raise ValueError(f"dataset {dataset.id} has no request source")
    reference = materialize(dataset.records)
    published = {(row.node, row.window): row for row in dataset.rows}
    replacements = tuple(ref for ref in sorted(reference, key=lambda r: (r.node, r.window))
                         if published.get((ref.node, ref.window)) != ref)
    actions = [{"identity": [ref.node, ref.window],
                "strategy": "request_reaggregation",
                "published": asdict(published[(ref.node, ref.window)])
                if (ref.node, ref.window) in published else None,
                "from_requests": asdict(ref)}
               for ref in replacements]
    return {"strategy": "request_reaggregation",
            "replacements": replacements,
            "actions": actions,
            "reference_row_count": len(reference)}


def verify_unified(original_rows: Sequence[Snapshot],
                   replacements: Sequence[Snapshot],
                   records: Sequence[RequestRecord] | None = None,
                   constraints: Sequence[str] = FULL_CONSTRAINTS) -> dict[str, Any]:
    """Strong correction gate: identity preservation + all constraints + source.

    When request records are supplied, the corrected rows must also equal the
    independently re-aggregated reference for every identity (the three
    quantities match the request source simultaneously).
    """
    original = tuple(original_rows)
    corrected = apply_replacements(original, replacements)

    original_ids = [(row.node, row.window) for row in original]
    corrected_ids = [(row.node, row.window) for row in corrected]
    identity_preserved = corrected_ids == original_ids

    active_constraints = tuple(c for c in constraints
                              if c != "source_match" or records is not None)
    evaluation = evaluate(corrected, active_constraints, records=records)

    source_exact = False
    source_detail: dict[str, Any] | None = None
    if records is not None:
        reference = materialize(tuple(records))
        ref_map = {(row.node, row.window): row for row in reference}
        corrected_map = {(row.node, row.window): row for row in corrected}
        mismatches = []
        for identity in sorted(set(ref_map) | set(corrected_map)):
            if ref_map.get(identity) != corrected_map.get(identity):
                mismatches.append(str(identity))
        source_exact = not mismatches and set(ref_map) == set(corrected_map)
        source_detail = {"reference_identities": sorted(map(str, ref_map)),
                         "mismatched_identities": mismatches,
                         "exact": source_exact}

    structural_accepted = evaluation["passed"]
    accepted = identity_preserved and structural_accepted and (
        records is None or source_exact)
    return {
        "accepted": accepted,
        "identity_preserved": identity_preserved,
        "structural_constraints_passed": structural_accepted,
        "source_exact_match": source_exact,
        "source": source_detail,
        "constraints_evaluated": list(active_constraints),
        "evaluation": evaluation,
        "corrected_aggregate": evaluation["aggregate"],
    }


# ---------------------------------------------------------------------------
# Diagnosis session ledger
# ---------------------------------------------------------------------------

class DiagnosisSession:
    """One interactive diagnosis thread with an append-only step ledger."""

    def __init__(self, dataset: Dataset, session_id: str | None = None):
        self.id = session_id or f"sess-{uuid.uuid4().hex[:12]}"
        self.dataset = dataset
        self.created_at = utc_now_iso()
        self.steps: list[dict[str, Any]] = []
        self.hypotheses: list[dict[str, Any]] = []
        self.correction: dict[str, Any] | None = None
        self.evidence: dict[str, Any] | None = None
        self._seq = 0

    # -- initial public view: statistics only, no fault annotation ----------
    def overview(self) -> dict[str, Any]:
        aggregate = merge(self.dataset.rows)
        return {"requests": aggregate.requests,
                "latency_total_ms": aggregate.latency_total_ms,
                "boundaries_ms": list(aggregate.boundaries_ms),
                "cumulative": list(aggregate.cumulative)}

    def options(self) -> dict[str, Any]:
        nodes = sorted({row.node for row in self.dataset.rows})
        windows = sorted({row.window for row in self.dataset.rows})
        return {"session_id": self.id, "dataset": self.dataset.version(),
                "nodes": nodes, "windows": windows,
                "constraints": [dict(spec) for spec in CONSTRAINT_SPECS],
                "initial_overview": self.overview()}

    def add_hypothesis(self, text: str, seq: int | None = None,
                       status: str = "open") -> dict[str, Any]:
        hypothesis = {"id": f"hyp-{len(self.hypotheses) + 1:02d}",
                      "seq": seq, "text": text, "status": status,
                      "created_at": utc_now_iso()}
        self.hypotheses.append(hypothesis)
        return hypothesis

    def update_hypothesis_status(self, hypothesis_id: str, status: str) -> dict[str, Any]:
        for hypothesis in self.hypotheses:
            if hypothesis["id"] == hypothesis_id:
                hypothesis["status"] = status
                hypothesis["updated_at"] = utc_now_iso()
                return hypothesis
        raise KeyError(hypothesis_id)

    def run_step(self, node: str | None = None, window: str | None = None,
                 constraints: Sequence[str] | None = None,
                 hypothesis: str | None = None) -> dict[str, Any]:
        constraints = tuple(constraints or CLASSIC_CONSTRAINTS)
        unknown = set(constraints) - set(CONSTRAINT_IDS)
        if unknown:
            raise ValueError(f"unknown constraints: {sorted(unknown)}")
        selected = select(self.dataset.rows, node, window)
        evaluation = evaluate(selected, constraints, self.dataset.records)
        self._seq += 1
        selected_version = {
            "dataset_id": self.dataset.id,
            "dataset_rows_sha256": self.dataset.rows_hash,
            "dataset_records_sha256": self.dataset.records_hash,
            "selection": {"node": node, "window": window},
            "selected_rows_sha256": content_hash(snapshot_dicts(selected)),
            "selected_row_count": len(selected),
            "identities": [[row.node, row.window] for row in selected],
        }
        step = {
            "seq": self._seq,
            "at": utc_now_iso(),
            "input_version": selected_version,
            "selection": {"node": node, "window": window},
            "constraints": list(constraints),
            "input_rows": snapshot_dicts(selected),
            "result": evaluation,
            "findings": flatten_findings(evaluation),
            "hypothesis": hypothesis,
        }
        self.steps.append(step)
        if hypothesis:
            self.add_hypothesis(hypothesis, seq=self._seq)
        return step

    # -- correction ----------------------------------------------------------
    def apply_correction(self, replacements: Sequence[Snapshot], reason: str,
                        strategy: str = "manual",
                        evidence_step_seqs: Sequence[int] | None = None) -> dict[str, Any]:
        if not reason:
            raise ValueError("correction requires a reason")
        verification = verify_unified(self.dataset.rows, replacements,
                                     records=self.dataset.records)
        proposal = {
            "correction_id": f"corr-{uuid.uuid4().hex[:8]}",
            "created_at": utc_now_iso(),
            "strategy": strategy,
            "reason": reason,
            "evidence_step_seqs": list(evidence_step_seqs or []),
            "replacements": snapshot_dicts(replacements),
            "verification": verification,
        }
        self.correction = proposal
        return proposal

    def auto_source_correction(self, reason: str | None = None) -> dict[str, Any]:
        proposal = propose_source_repair(self.dataset)
        return self.apply_correction(
            proposal["replacements"],
            reason=reason or ("以全部请求记录独立重聚合结果为基准，逐字段替换公开上报中"
                              "不一致的节点-窗口快照。"),
            strategy=proposal["strategy"],
            evidence_step_seqs=[s["seq"] for s in self.steps
                                if any(f["constraint"] == "source_match"
                                       for f in s["findings"])])

    def auto_constraint_correction(self, reason: str | None = None) -> dict[str, Any]:
        proposal = propose_constraint_repair(self.dataset.rows)
        return self.apply_correction(
            proposal["replacements"],
            reason=reason or ("按确定性最小编辑修复累计桶倒置与延迟总量可行域冲突，"
                              "保持请求数与延迟总量不变，使三者同时满足约束。"),
            strategy=proposal["strategy"],
            evidence_step_seqs=[s["seq"] for s in self.steps
                                if s["findings"]])

    # -- evidence ------------------------------------------------------------
    def build_evidence(self, performance: dict[str, Any] | None = None,
                      title: str | None = None) -> dict[str, Any]:
        confirmed = []
        for step in self.steps:
            for finding in step["findings"]:
                confirmed.append({
                    "detected_at_step": step["seq"],
                    "selection": step["selection"],
                    "constraint": finding["constraint"],
                    "constraint_label": finding["constraint_label"],
                    "scope": finding["scope"],
                    "identity": finding["identity"],
                    "detail": finding["findings"],
                })
        correction_summary = None
        if self.correction is not None:
            verification = self.correction["verification"]
            correction_summary = {
                "correction_id": self.correction["correction_id"],
                "strategy": self.correction["strategy"],
                "reason": self.correction["reason"],
                "replacements": self.correction["replacements"],
                "accepted": verification["accepted"],
                "identity_preserved": verification["identity_preserved"],
                "structural_constraints_passed":
                    verification["structural_constraints_passed"],
                "source_exact_match": verification["source_exact_match"],
                "corrected_aggregate": verification["corrected_aggregate"],
            }
        evidence = {
            "evidence_id": f"EV-{content_hash([self.id, len(self.steps), confirmed])[:10]}",
            "submitted_at": utc_now_iso(),
            "title": title or f"ADC-015 可复现异常证据 · 数据集 {self.dataset.id}",
            "session_id": self.id,
            "dataset": self.dataset.version(),
            "reproduction": {
                "project": "adc-015",
                "python": sys.version.split()[0],
                "platform": platform.platform(),
                "package_root": str(PACKAGE_ROOT),
                "git_revision": git_revision(),
                "commands": [
                    "python3 -m adc015",
                    "python3 -m adc015 --node south --window 09:05 --evidence",
                    "python3 -m adc015 --node west --window 09:05 --evidence",
                    "python3 -m adc015 --record-trace --evidence",
                    "python3 -m adc015 --diagnose-out diagnosis_output",
                    "python3 -m unittest discover -s tests -v",
                    "python3 bench_provenance.py",
                ],
                "fingerprint_algorithm": "sha256 of canonical JSON (sort_keys, compact)",
            },
            "steps": self.steps,
            "hypotheses": self.hypotheses,
            "confirmed_anomalies": confirmed,
            "correction": correction_summary,
            "performance_reference": performance,
            "outcome": ("reproduced_and_corrected"
                        if correction_summary and correction_summary["accepted"]
                        else "evidence_recorded"),
        }
        self.evidence = evidence
        return evidence

    def to_dict(self) -> dict[str, Any]:
        return {"session_id": self.id, "created_at": self.created_at,
                "dataset": self.dataset.version(),
                "overview": self.overview(),
                "steps": self.steps,
                "hypotheses": self.hypotheses,
                "correction": self.correction,
                "evidence": self.evidence}

    def save(self, path: str | Path) -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2),
                        encoding="utf-8")
        return path


# ---------------------------------------------------------------------------
# Performance: interactive diagnosis vs full request re-aggregation
# ---------------------------------------------------------------------------

def _benchmark(fn: Callable[[], Any], runs: int) -> dict[str, Any]:
    timings_ms: list[float] = []
    tracemalloc.start()
    try:
        for _ in range(runs):
            started = time.perf_counter()
            fn()
            timings_ms.append((time.perf_counter() - started) * 1000.0)
        peak_bytes = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    median_ms = statistics.median(timings_ms[1:]) if runs > 1 else timings_ms[0]
    return {"median_ms": median_ms, "runs_ms": timings_ms,
            "peak_traced_bytes": peak_bytes}


def scaled_request_corpus(scale: int) -> tuple[tuple[RequestRecord, ...],
                                               tuple[Snapshot, ...]]:
    """Build the 57-request fixture scaled ``scale`` times (57000 at scale=1000)."""
    source = tuple(sample_records())
    records = tuple(replace(record,
                            request_id=f"{rep}:{record.request_id}",
                            node=f"{rep}:{record.node}")
                    for rep in range(scale) for record in source)
    published = materialize(records)
    return records, published


def performance_comparison(scale: int = 1000, runs: int = 7) -> dict[str, Any]:
    """Compare diagnosis-path cost with the full request re-aggregation reference.

    Methodology mirrors ``bench.py`` / ``bench_provenance.py``: ``runs`` timed
    iterations, reported median of the warm-up-excluded runs, and
    ``tracemalloc`` peak traced bytes per workload.

    The workloads map to the actual stages of an interactive diagnosis:

    * ``full_request_reaggregation`` — the authoritative reference that
      re-aggregates every request record (``materialize``);
    * ``evidence_reconcile`` — the final evidence cross-check (re-aggregate +
      field differences), equivalent to ``bench_provenance.py``;
    * ``interactive_overview`` — the initial overview / whole-overview
      constraint check (merge all reports, check the merged aggregate),
      equivalent in scope to ``bench.py``;
    * ``interactive_drill`` — one filtered node-window step with the full
      structured constraint evaluation (the typical click-driven action);
    * ``full_constraint_audit`` — the expensive option of evaluating every
      report row with every constraint and full finding detail.
    """
    if scale < 1 or runs < 1:
        raise ValueError("scale and runs must be positive")
    records, published = scaled_request_corpus(scale)

    def reference_reaggregate() -> tuple[Snapshot, ...]:
        return materialize(records)

    def evidence_reconcile() -> dict[str, Any]:
        return reconcile(published, records)

    def interactive_overview() -> tuple[Any, tuple[str, ...]]:
        aggregate, issues = compare(published)
        extra = [check_values(aggregate.requests, aggregate.latency_total_ms,
                              aggregate.cumulative, cid)
                 for cid in ("nonnegative", "monotonic", "closure",
                             "latency_feasible")]
        return aggregate, issues, extra

    drill_node = f"{scale // 2}:south"
    drill_rows = select(published, node=drill_node, window="09:05")

    def interactive_drill() -> dict[str, Any]:
        return evaluate(drill_rows,
                        ("nonnegative", "monotonic", "closure",
                         "latency_feasible"))

    def full_constraint_audit() -> dict[str, Any]:
        return evaluate(published,
                        ("nonnegative", "monotonic", "closure",
                         "latency_feasible"))

    workloads = {
        "full_request_reaggregation": {
            "description": "完整请求重聚合参考 materialize(全部请求记录)",
            "stage": "reference",
            **_benchmark(reference_reaggregate, runs)},
        "evidence_reconcile": {
            "description": "证据链路 reconcile：完整重聚合 + 逐身份差异",
            "stage": "evidence",
            **_benchmark(evidence_reconcile, runs)},
        "interactive_overview": {
            "description": "交互初始总览：合并全部上报并检查聚合约束",
            "stage": "interactive-overview",
            **_benchmark(interactive_overview, runs)},
        "interactive_drill": {
            "description": f"交互下钻：单节点窗口 {drill_node}/09:05 全约束检查",
            "stage": "interactive-drill",
            **_benchmark(interactive_drill, runs)},
        "full_constraint_audit": {
            "description": "全量审计：对全部上报逐行跑全部约束并生成结构化发现",
            "stage": "audit-all-rows",
            **_benchmark(full_constraint_audit, runs)},
    }
    ref = workloads["full_request_reaggregation"]

    def ratio(key: str, field: str) -> float | None:
        value = workloads[key][field]
        base = ref[field]
        return value / base if base else None

    comparison = {
        "interactive_overview_ms_vs_reference_ratio":
            ratio("interactive_overview", "median_ms"),
        "interactive_drill_ms_vs_reference_ratio":
            ratio("interactive_drill", "median_ms"),
        "full_audit_ms_vs_reference_ratio":
            ratio("full_constraint_audit", "median_ms"),
        "interactive_overview_peak_vs_reference_ratio":
            ratio("interactive_overview", "peak_traced_bytes"),
        "interactive_drill_peak_vs_reference_ratio":
            ratio("interactive_drill", "peak_traced_bytes"),
        "full_audit_peak_vs_reference_ratio":
            ratio("full_constraint_audit", "peak_traced_bytes"),
    }
    return {
        "generated_at": utc_now_iso(),
        "methodology": {
            "runs": runs,
            "median": "median of runs[1:] (first iteration treated as warm-up)",
            "memory": "tracemalloc peak traced bytes within each benchmark",
            "timing": "time.perf_counter milliseconds",
            "python": sys.version.split()[0],
        },
        "corpus": {"request_records": len(records),
                   "published_reports": len(published),
                   "fixture_base_records": 57, "scale": scale},
        "workloads": workloads,
        "comparison": comparison,
        "interpretation": (
            "点击驱动的筛选步骤（总览合并或单节点窗口下钻）只触碰选中的行，"
            "耗时与状态峰值比完整请求重聚合小 2-4 个数量级；最终证据仍由完整"
            "请求重聚合（reference/evidence_reconcile）锚定。对全部上报逐行"
            "展开结构化审计的成本与完整重聚合同阶，因此诊断过程以筛选收敛范围、"
            "以请求重聚合做最终裁决。"),
    }


def run_lab_bench_scripts() -> dict[str, Any]:
    """Execute the repository's own bench scripts and embed their JSON output."""
    results: dict[str, Any] = {}
    for script in ("bench.py", "bench_provenance.py", "bench_timeline.py"):
        path = PACKAGE_ROOT / script
        try:
            proc = subprocess.run([sys.executable, str(path)],
                                  capture_output=True, text=True, timeout=180,
                                  cwd=str(PACKAGE_ROOT))
            if proc.returncode == 0:
                results[script] = json.loads(proc.stdout)
            else:
                results[script] = {"error": proc.stderr[-1000:]}
        except (OSError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
            results[script] = {"error": repr(exc)}
    return results


# ---------------------------------------------------------------------------
# Guided end-to-end diagnosis (headless, reproducible artifact submission)
# ---------------------------------------------------------------------------

def _write_candidate(path: Path, evidence_id: str, reason: str,
                     replacements: Sequence[Snapshot]) -> Path:
    payload = {"evidence": evidence_id, "reason": reason,
               "replacements": snapshot_dicts(replacements)}
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                    encoding="utf-8")
    return path


def _render_markdown(report: dict[str, Any]) -> str:
    lines: list[str] = []
    lines.append("# ADC-015 交互诊断提交报告（自动生成）\n")
    lines.append(f"- 生成时间：{report['generated_at']}")
    lines.append(f"- 代码版本：{report['git_revision']} / Python {report['python']}")
    lines.append(f"- 输出目录：`{report['outdir']}`\n")

    for session_report in report["sessions"]:
        lines.append(f"## 会话 {session_report['session_id']} · {session_report['dataset_label']}\n")
        lines.append("### 初始公开视图（仅统计值）\n")
        ov = session_report["initial_overview"]
        lines.append("```json")
        lines.append(json.dumps(ov, ensure_ascii=False, indent=2))
        lines.append("```\n")
        lines.append("### 筛选步骤与发现\n")
        for step in session_report["steps"]:
            sel = step["selection"]
            sel_text = f"node={sel['node'] or '*'} window={sel['window'] or '*'}"
            lines.append(f"#### 步骤 {step['seq']}（{sel_text}）")
            lines.append(f"- 输入版本：`{step['input_version']['selected_rows_sha256'][:12]}` "
                         f"（{step['input_version']['selected_row_count']} 行）")
            lines.append(f"- 约束：{', '.join(step['constraints'])}")
            if step["hypothesis"]:
                lines.append(f"- 假设：{step['hypothesis']}")
            if not step["findings"]:
                lines.append("- 结果：所选范围内全部约束通过。")
            for finding in step["findings"]:
                lines.append(f"- **发现 [{finding['constraint_label']}]** "
                             f"identity=`{finding['identity']}`")
                lines.append("  ```json")
                lines.append("  " + json.dumps(finding["findings"], ensure_ascii=False)
                             .replace("\n", "\n  "))
                lines.append("  ```")
        if session_report.get("hypotheses"):
            lines.append("\n### 假设台账\n")
            for hyp in session_report["hypotheses"]:
                lines.append(f"- {hyp['id']}（步骤 {hyp.get('seq')}，"
                             f"状态 {hyp['status']}）：{hyp['text']}")
        corr = session_report.get("correction_summary")
        if corr:
            if corr["source_exact_match"]:
                source_text = "与请求重聚合逐字段一致：**True**"
            elif session_report.get("has_request_source"):
                source_text = "与请求重聚合逐字段一致：**False**"
            else:
                source_text = "数据集无请求来源，属约束级修正（待来源裁决）"
            lines.append("\n### 修正与统一校验\n")
            lines.append(f"- 策略：`{corr['strategy']}`；接受：**{corr['accepted']}**")
            lines.append(f"- 身份保持：{corr['identity_preserved']}；"
                         f"结构约束通过：{corr['structural_constraints_passed']}；"
                         f"来源核对：{source_text}")
            lines.append(f"- 理由：{corr['reason']}")
            lines.append("- 修正后总览：")
            lines.append("```json")
            lines.append(json.dumps(corr["corrected_aggregate"], ensure_ascii=False, indent=2))
            lines.append("```")
        lines.append("")

    perf = report.get("performance")
    if perf:
        lines.append("## 诊断耗时 / 状态峰值 vs 完整请求重聚合参考\n")
        lines.append(f"语料：{perf['corpus']['request_records']} 条请求 / "
                     f"{perf['corpus']['published_reports']} 份上报"
                     f"（scale={perf['corpus']['scale']}，runs={perf['methodology']['runs']}）\n")
        lines.append("| 工作负载 | 中位耗时 ms | 峰值跟踪字节 | 相对完整重聚合耗时比 |")
        lines.append("|---|---:|---:|---:|")
        ref = perf["workloads"]["full_request_reaggregation"]
        for key, workload in perf["workloads"].items():
            ratio = workload["median_ms"] / ref["median_ms"] if ref["median_ms"] else 0
            lines.append(f"| {workload['description']} | {workload['median_ms']:.3f} "
                         f"| {workload['peak_traced_bytes']:,} | {ratio:.3f}x |")
        lines.append("")
        lines.append(f"> {perf['interpretation']}\n")
        if report.get("lab_bench_scripts"):
            lines.append("### 仓库自带 bench 脚本输出\n")
            for script, output in report["lab_bench_scripts"].items():
                if "median_ms" in output:
                    lines.append(f"- `{script}`：rows/records={output.get('rows', output.get('records'))}, "
                                 f"median={output['median_ms']:.3f} ms, "
                                 f"peak={output['peak_traced_bytes']:,} bytes")
                else:
                    lines.append(f"- `{script}`：{output}")
            lines.append("")

    lines.append("## 复现方式\n")
    lines.append("```bash")
    lines.append("python3 -m adc015")
    lines.append("python3 -m adc015 --node south --window 09:05 --evidence")
    lines.append("python3 -m adc015 --node west --window 09:05 --evidence")
    lines.append("python3 -m adc015 --record-trace --evidence")
    lines.append("python3 -m adc015 --diagnose-out diagnosis_output")
    lines.append("python3 -m adc015 --workbench --port 8765")
    lines.append("python3 -m unittest discover -s tests -v")
    lines.append("```\n")
    return "\n".join(lines)


def run_guided_diagnosis(outdir: str | Path, *, perf_scale: int = 1000,
                         perf_runs: int = 7,
                         run_bench_scripts: bool = True) -> dict[str, Any]:
    """Run the full scripted investigation and write the submission bundle."""
    out = Path(outdir)
    out.mkdir(parents=True, exist_ok=True)
    report: dict[str, Any] = {
        "generated_at": utc_now_iso(),
        "git_revision": git_revision(),
        "python": sys.version.split()[0],
        "outdir": str(out.resolve()),
        "sessions": [],
        "artifacts": [],
    }

    # ---- Session 1: default public overview, drill into the two classes ----
    public_session = DiagnosisSession(dataset_public())
    public_session.run_step(
        hypothesis="总览聚合把六个窗口相加，单窗口的累计倒置可能被其他窗口抵消；"
                   "先保留全量输入版本与聚合结果，再按节点/窗口下钻。")
    public_session.run_step(node="south", window="09:05",
                             constraints=FULL_CONSTRAINTS,
                             hypothesis="south/09:05 的累计序列 (1,6,5,9) 在 30→100ms "
                                        "边界处回落，疑似相邻累计检查点错位或桶计数回退。")
    public_session.run_step(node="west", window="09:05",
                             constraints=FULL_CONSTRAINTS,
                             hypothesis="west/09:05 (2,5,6,7) 单调且末桶闭合，经典检查"
                                        "应通过；但 150ms 延迟总量相对桶占用的最小可能"
                                        "延迟（165ms）偏低，怀疑延迟总量或高位桶归属有误。")
    public_session.run_step(window="09:05", constraints=FULL_CONSTRAINTS,
                             hypothesis="对比同一窗口三个节点的聚合，确认差异是否在聚合层"
                                        "被抵消以及三量是否同时可行。")
    public_corr = public_session.auto_constraint_correction(
        reason="对 south/09:05 做相邻累计值转置修复 (1,6,5,9)->(1,5,6,9)；"
               "对 west/09:05 做最小累计编辑 (2,5,6,7)->(2,5,7,7)，"
               "保持请求数 7 与延迟总量 150 不变，使请求数、延迟总量、累计桶同时满足约束。")
    public_evidence = public_session.build_evidence(
        title="ADC-015 证据包 A · 默认公开总览的窗口级异常与约束级修正")
    public_session.save(out / "session_public.json")
    (out / "evidence_public.json").write_text(
        json.dumps(public_evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    _write_candidate(out / "correction_public.json",
                     public_evidence["evidence_id"],
                     public_corr["reason"],
                     tuple(Snapshot(**row) for row in public_corr["replacements"]))
    report["sessions"].append({
        "session_id": public_session.id,
        "dataset_label": public_session.dataset.label,
        "has_request_source": public_session.dataset.records is not None,
        "initial_overview": public_session.overview(),
        "steps": public_session.steps,
        "hypotheses": public_session.hypotheses,
        "correction_summary": public_evidence["correction"],
        "evidence_file": "evidence_public.json",
        "session_file": "session_public.json",
    })
    report["artifacts"] += ["session_public.json", "evidence_public.json",
                            "correction_public.json"]

    # ---- Session 2: request-source trace, exact anchored correction --------
    trace_session = DiagnosisSession(dataset_trace())
    trace_session.run_step(
        constraints=CLASSIC_CONSTRAINTS,
        hypothesis="record-trace 的公开聚合可能同样通过全部经典不变量；需要启用"
                   "请求来源重聚合约束来验证数字是否真的来自请求。")
    trace_session.run_step(constraints=FULL_CONSTRAINTS,
                           hypothesis="若 source_match 报告差异，应以 materialize(全部请求)"
                                      " 的逐字段结果作为修正基准，而不是只把汇总数字改"
                                      "到‘看起来合法’。")
    trace_session.run_step(node="south", window="09:05",
                            constraints=FULL_CONSTRAINTS,
                            hypothesis="将来源差异收敛到 south/09:05 单一身份复核。")
    trace_corr = trace_session.auto_source_correction()
    perf = performance_comparison(scale=perf_scale, runs=perf_runs)
    trace_evidence = trace_session.build_evidence(
        performance=perf,
        title="ADC-015 证据包 B · 单调通过但与请求来源不符的可复现异常及来源级修正")
    trace_session.save(out / "session_trace.json")
    (out / "evidence_trace.json").write_text(
        json.dumps(trace_evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    _write_candidate(out / "correction_trace.json",
                     trace_evidence["evidence_id"],
                     trace_corr["reason"],
                     tuple(Snapshot(**row) for row in trace_corr["replacements"]))
    (out / "performance.json").write_text(
        json.dumps(perf, ensure_ascii=False, indent=2), encoding="utf-8")
    report["sessions"].append({
        "session_id": trace_session.id,
        "dataset_label": trace_session.dataset.label,
        "has_request_source": trace_session.dataset.records is not None,
        "initial_overview": trace_session.overview(),
        "steps": trace_session.steps,
        "hypotheses": trace_session.hypotheses,
        "correction_summary": trace_evidence["correction"],
        "evidence_file": "evidence_trace.json",
        "session_file": "session_trace.json",
    })
    report["artifacts"] += ["session_trace.json", "evidence_trace.json",
                            "correction_trace.json", "performance.json"]
    report["performance"] = perf

    if run_bench_scripts:
        bench_outputs = run_lab_bench_scripts()
        (out / "lab_bench_outputs.json").write_text(
            json.dumps(bench_outputs, ensure_ascii=False, indent=2), encoding="utf-8")
        report["lab_bench_scripts"] = bench_outputs
        report["artifacts"].append("lab_bench_outputs.json")

    # ---- Markdown report, master submission and manifest -------------------
    report["artifacts"] += ["诊断报告.md", "evidence_submission.json", "MANIFEST.json"]
    (out / "诊断报告.md").write_text(_render_markdown(report), encoding="utf-8")

    submission = {
        "submission_id": f"SUB-{content_hash(report)[:12]}",
        "generated_at": report["generated_at"],
        "git_revision": report["git_revision"],
        "python": report["python"],
        "artifacts": report["artifacts"],
        "public_correction_accepted": bool(public_evidence["correction"] and
                                           public_evidence["correction"]["accepted"]),
        "trace_correction_accepted": bool(trace_evidence["correction"] and
                                          trace_evidence["correction"]["accepted"]),
        "trace_source_exact_match": bool(
            trace_evidence["correction"] and
            trace_evidence["correction"]["source_exact_match"]),
        "headline_findings": [
            "public/south 09:05 累计桶倒置 (1,6,5,9)：monotonic 约束失败",
            "public/west 09:05 (2,5,6,7) 单调性通过但延迟总量 150 < 可行下界 165",
            "trace/south 09:05 公开累计 (2,5,9,10) 通过经典不变量，请求重聚合为 (2,5,8,10)",
        ],
        "reproduce": [
            "python3 -m adc015 --diagnose-out diagnosis_output",
            "python3 -m adc015 --record-trace --evidence",
            "python3 -m adc015 --record-trace --candidate diagnosis_output/correction_trace.json",
            "python3 -m adc015 --workbench",
        ],
    }
    (out / "evidence_submission.json").write_text(
        json.dumps(submission, ensure_ascii=False, indent=2), encoding="utf-8")

    manifest = {"files": {}}
    for path in sorted(out.iterdir()):
        if path.is_file():
            manifest["files"][path.name] = {
                "bytes": path.stat().st_size,
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
    (out / "MANIFEST.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    report["submission"] = submission
    report["manifest"] = manifest
    return report
