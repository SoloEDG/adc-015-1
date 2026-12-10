import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from adc015.snapshots import Snapshot
from adc015.workbench import (CLASSIC_CONSTRAINTS, FULL_CONSTRAINTS,
                              DiagnosisSession, apply_replacements,
                              content_hash, dataset_public, dataset_trace,
                              feasible_latency_range, load_dataset,
                              list_datasets, performance_comparison,
                              run_guided_diagnosis, verify_unified)
from adc015.web import SessionRegistry, build_server


class ConstraintEngineTests(unittest.TestCase):
    def test_feasible_range_uses_inclusive_integer_bounds(self):
        # west/09:05: increments (2, 3, 1, 1) -> minimum 165 ms.
        minimum, maximum, increments = feasible_latency_range((2, 5, 6, 7))
        self.assertEqual(increments, (2, 3, 1, 1))
        self.assertEqual((minimum, maximum), (165, 1210))
        self.assertFalse(minimum <= 150 <= maximum)
        self.assertTrue(minimum <= 165 <= maximum)

    def test_public_dataset_pins_two_distinct_anomaly_classes(self):
        session = DiagnosisSession(dataset_public())
        overview = session.overview()
        # The initial view is exactly the public statistics shape.
        self.assertEqual(set(overview),
                         {"requests", "latency_total_ms", "boundaries_ms", "cumulative"})
        self.assertEqual((overview["requests"], overview["latency_total_ms"]), (51, 1470))

        south = session.run_step(node="south", window="09:05",
                                 constraints=FULL_CONSTRAINTS)
        south_findings = {(f["constraint"], tuple(f["identity"] or ()))
                          for f in south["findings"]}
        self.assertIn(("monotonic", ("south", "09:05")), south_findings)
        monotonic = [c for r in south["result"]["row_results"]
                     for c in r["checks"] if c["constraint"] == "monotonic"][0]
        self.assertEqual(monotonic["status"], "fail")
        self.assertEqual(monotonic["findings"][0]["increment"], -1)

        west = session.run_step(node="west", window="09:05",
                                constraints=FULL_CONSTRAINTS)
        mono = [c for r in west["result"]["row_results"]
                for c in r["checks"] if c["constraint"] == "monotonic"][0]
        feasible = [c for r in west["result"]["row_results"]
                    for c in r["checks"] if c["constraint"] == "latency_feasible"][0]
        self.assertEqual(mono["status"], "pass")  # passes monotonicity ...
        self.assertEqual(feasible["status"], "fail")  # ... but not three-way consistency
        self.assertEqual(feasible["findings"][0]["shortfall_ms"], 15)

    def test_full_sweep_classic_constraints_still_reveal_row_level_fault(self):
        session = DiagnosisSession(dataset_public())
        step = session.run_step(constraints=CLASSIC_CONSTRAINTS)
        # Aggregate-only legacy compare passes; the per-row sweep must not hide R4.
        self.assertIn(["south", "09:05"], step["result"]["failed_identities"])
        agg_checks = {c["constraint"]: c["status"] for c in step["result"]["aggregate_checks"]}
        self.assertEqual(agg_checks["monotonic"], "pass")

    def test_step_ledger_preserves_input_version_result_and_hypothesis(self):
        dataset = dataset_public()
        session = DiagnosisSession(dataset)
        step = session.run_step(node="west", window="09:05",
                                constraints=("monotonic", "latency_feasible"),
                                hypothesis="延迟总量可能低估")
        self.assertEqual(step["seq"], 1)
        version = step["input_version"]
        self.assertEqual(version["dataset_rows_sha256"], dataset.rows_hash)
        self.assertEqual(version["selected_row_count"], 1)
        self.assertEqual(version["identities"], [["west", "09:05"]])
        self.assertEqual(version["selected_rows_sha256"],
                         content_hash([{"node": "west", "window": "09:05",
                                        "requests": 7, "latency_total_ms": 150,
                                        "cumulative": [2, 5, 6, 7]}]))
        self.assertEqual(step["hypothesis"], "延迟总量可能低估")
        self.assertEqual(session.hypotheses[0]["text"], "延迟总量可能低估")
        # Full ledger is JSON serializable and round-trips.
        blob = json.dumps(session.to_dict(), ensure_ascii=False)
        restored = json.loads(blob)
        self.assertEqual(restored["steps"][0]["input_version"]["selection"],
                         {"node": "west", "window": "09:05"})
        with tempfile.TemporaryDirectory() as tmp:
            path = session.save(Path(tmp) / "session.json")
            on_disk = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(on_disk["session_id"], session.id)


class TraceSourceTests(unittest.TestCase):
    def test_trace_passes_classic_but_fails_source_reconcile(self):
        session = DiagnosisSession(dataset_trace())
        classic = session.run_step(constraints=CLASSIC_CONSTRAINTS)
        self.assertTrue(classic["result"]["passed"])
        full = session.run_step(constraints=FULL_CONSTRAINTS)
        self.assertEqual(full["result"]["failed_identities"], [["south", "09:05"]])
        source_check = next(c for r in full["result"]["row_results"]
                            for c in r["checks"]
                            if c["constraint"] == "source_match" and c["status"] == "fail")
        delta = source_check["findings"][0]["per_bucket"][0]
        self.assertEqual((delta["boundary_ms"], delta["published"],
                           delta["from_requests"]), (100, 9, 8))
        self.assertEqual(full["result"]["source"]["difference_count"], 1)

    def test_source_anchored_correction_is_exact_and_accepted(self):
        session = DiagnosisSession(dataset_trace())
        session.run_step(constraints=FULL_CONSTRAINTS)
        proposal = session.auto_source_correction()
        verification = proposal["verification"]
        self.assertTrue(verification["accepted"])
        self.assertTrue(verification["source_exact_match"])
        self.assertTrue(verification["identity_preserved"])
        self.assertEqual(len(proposal["replacements"]), 1)
        replacement = proposal["replacements"][0]
        self.assertEqual((replacement["node"], replacement["window"]), ("south", "09:05"))
        self.assertEqual(replacement["cumulative"], [2, 5, 8, 10])
        self.assertEqual(verification["corrected_aggregate"],
                         {"requests": 57, "latency_total_ms": 2632,
                          "boundaries_ms": [10, 30, 100, 1000],
                          "cumulative": [14, 28, 43, 57]})

    def test_plausible_but_wrong_fix_is_rejected_by_source_gate(self):
        dataset = dataset_trace()
        wrong = Snapshot("south", "09:05", 10, 430, (2, 5, 9, 10))  # unchanged bad row
        verification = verify_unified(dataset.rows, (wrong,), dataset.records)
        self.assertFalse(verification["accepted"])
        self.assertFalse(verification["source_exact_match"])
        shifted = Snapshot("south", "09:05", 10, 430, (2, 5, 7, 10))
        verification2 = verify_unified(dataset.rows, (shifted,), dataset.records)
        self.assertFalse(verification2["accepted"])
        self.assertFalse(verification2["source_exact_match"])

    def test_unknown_replacement_identity_rejected(self):
        with self.assertRaises(ValueError):
            apply_replacements(dataset_public().rows,
                               (Snapshot("ghost", "09:00", 1, 1, (1, 1, 1, 1)),))


class PublicRepairAndEvidenceTests(unittest.TestCase):
    def test_constraint_repair_makes_all_three_quantities_consistent(self):
        session = DiagnosisSession(dataset_public())
        session.run_step(node="south", window="09:05", constraints=FULL_CONSTRAINTS)
        session.run_step(node="west", window="09:05", constraints=FULL_CONSTRAINTS)
        proposal = session.auto_constraint_correction()
        v = proposal["verification"]
        self.assertTrue(v["accepted"])
        self.assertTrue(v["structural_constraints_passed"])
        agg = v["corrected_aggregate"]
        self.assertEqual((agg["requests"], agg["latency_total_ms"]), (51, 1470))
        self.assertEqual(agg["cumulative"], [11, 33, 45, 51])
        # Every corrected row passes every structural + feasibility constraint.
        for row in v["evaluation"]["row_results"]:
            self.assertNotIn("fail", [c["status"] for c in row["checks"]])

    def test_evidence_bundle_is_reproducible(self):
        session = DiagnosisSession(dataset_trace())
        session.run_step(constraints=FULL_CONSTRAINTS, hypothesis="来源偏差假设")
        session.auto_source_correction()
        evidence = session.build_evidence()
        self.assertEqual(evidence["outcome"], "reproduced_and_corrected")
        self.assertTrue(evidence["evidence_id"].startswith("EV-"))
        self.assertIn("python3 -m adc015 --record-trace --evidence",
                      evidence["reproduction"]["commands"])
        self.assertEqual(evidence["dataset"]["rows_sha256"],
                         dataset_trace().rows_hash)
        self.assertEqual(len(evidence["confirmed_anomalies"]), 1)
        json.dumps(evidence, ensure_ascii=False)  # fully serializable


class GuidedRunAndPerformanceTests(unittest.TestCase):
    def test_guided_diagnosis_writes_submission_bundle(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = run_guided_diagnosis(Path(tmp) / "out", perf_scale=2,
                                          perf_runs=3, run_bench_scripts=False)
            out = Path(tmp) / "out"
            for name in ("session_public.json", "evidence_public.json",
                         "correction_public.json", "session_trace.json",
                         "evidence_trace.json", "correction_trace.json",
                         "performance.json", "evidence_submission.json",
                         "MANIFEST.json", "诊断报告.md"):
                self.assertTrue((out / name).is_file(), name)
            submission = report["submission"]
            self.assertTrue(submission["public_correction_accepted"])
            self.assertTrue(submission["trace_correction_accepted"])
            self.assertTrue(submission["trace_source_exact_match"])
            candidate = json.loads((out / "correction_trace.json").read_text("utf-8"))
            self.assertTrue(candidate["evidence"])
            self.assertTrue(candidate["reason"])
            self.assertEqual(candidate["replacements"][0]["cumulative"], [2, 5, 8, 10])
            # The CLI-compatible candidate must also pass the legacy gate.
            from adc015.evidence import verify_correction
            from adc015.provenance import sample_published
            from adc015.__main__ import snapshot_from_json
            replacements = tuple(snapshot_from_json(row) for row in candidate["replacements"])
            self.assertTrue(verify_correction(sample_published(), replacements)["accepted"])
            manifest = json.loads((out / "MANIFEST.json").read_text("utf-8"))
            self.assertIn("evidence_submission.json", manifest["files"])

    def test_performance_comparison_shape_and_ratios(self):
        perf = performance_comparison(scale=2, runs=3)
        self.assertEqual(perf["corpus"]["request_records"], 114)
        self.assertIn("full_request_reaggregation", perf["workloads"])
        ref = perf["workloads"]["full_request_reaggregation"]
        self.assertGreater(ref["median_ms"], 0)
        self.assertGreater(ref["peak_traced_bytes"], 0)
        self.assertEqual(len(ref["runs_ms"]), 3)
        self.assertIsNotNone(
            perf["comparison"]["interactive_drill_ms_vs_reference_ratio"])

    def test_dataset_registry_covers_all_entry_points(self):
        ids = {d["id"] for d in list_datasets()}
        self.assertEqual(ids, {"public", "stream", "trace", "timeline"})
        stream = load_dataset("stream")
        outcomes = stream.meta["ledger_outcomes"]
        self.assertIn("accepted", outcomes)
        self.assertGreaterEqual(outcomes.get("duplicate", 0), 1)
        self.assertGreaterEqual(outcomes.get("stale", 0), 1)
        timeline = load_dataset("timeline")
        step = DiagnosisSession(timeline).run_step(constraints=FULL_CONSTRAINTS)
        self.assertTrue(step["findings"])  # cross-window split is observable


class HttpApiTests(unittest.TestCase):
    def setUp(self):
        self.registry = SessionRegistry()
        self.server = build_server("127.0.0.1", 0, self.registry)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    def _get(self, path):
        with urllib.request.urlopen(self.base + path, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    def _post(self, path, payload):
        request = urllib.request.Request(
            self.base + path, data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(request, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    def test_static_index_and_api_journey(self):
        with urllib.request.urlopen(self.base + "/", timeout=10) as resp:
            html = resp.read().decode("utf-8")
        self.assertIn("ADC-015", html)
        self.assertIn("app.js", html)
        status, health = self._get("/api/health")
        self.assertEqual(status, 200)
        self.assertTrue(health["ok"])

        status, created = self._post("/api/sessions", {"dataset": "public"})
        self.assertEqual(status, 201)
        options = created["session"]
        sid = options["session_id"]
        self.assertEqual(set(options["initial_overview"]),
                         {"requests", "latency_total_ms", "boundaries_ms", "cumulative"})

        status, stepped = self._post(f"/api/sessions/{sid}/step",
                                     {"node": "south", "window": "09:05",
                                      "constraints": FULL_CONSTRAINTS,
                                      "hypothesis": "api 假设"})
        self.assertEqual(status, 200)
        self.assertTrue(stepped["step"]["findings"])

        status, corrected = self._post(f"/api/sessions/{sid}/correction",
                                       {"mode": "constraint"})
        self.assertEqual(status, 200)
        self.assertTrue(corrected["correction"]["verification"]["accepted"])

        status, evidence = self._post(f"/api/sessions/{sid}/evidence",
                                      {"with_performance": False})
        self.assertEqual(status, 200)
        self.assertEqual(evidence["evidence"]["outcome"], "reproduced_and_corrected")

        status, fetched = self._get(f"/api/sessions/{sid}")
        self.assertEqual(len(fetched["session"]["steps"]), 1)

        # Unknown session -> 404 JSON error.
        try:
            self._get("/api/sessions/sess-does-not-exist")
            self.fail("expected 404")
        except urllib.error.HTTPError as exc:
            self.assertEqual(exc.code, 404)

    def test_performance_endpoint(self):
        _, perf = self._get("/api/performance?scale=2&runs=2")
        self.assertEqual(perf["corpus"]["request_records"], 114)


if __name__ == "__main__":
    unittest.main()
