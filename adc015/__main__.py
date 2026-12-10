import argparse
import importlib.util
import json
import os
from pathlib import Path
from dataclasses import asdict
from .diagnose import compare
from .evidence import report, verify_correction, verify_repair
from .ledger import replay, sample_trace
from .provenance import reconcile, sample_published, sample_records
from .snapshots import Snapshot, samples


def snapshot_from_json(data):
    return Snapshot(data["node"], data["window"], data["requests"],
                    data["latency_total_ms"], tuple(data["cumulative"]))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--node")
    parser.add_argument("--window")
    parser.add_argument("--evidence", action="store_true")
    parser.add_argument("--stream", action="store_true",
                        help="replay versioned node-window arrivals before aggregation")
    parser.add_argument("--record-trace", action="store_true",
                        help="use reports with separate request-level observations")
    parser.add_argument("--workbench", action="store_true",
                        help="launch the interactive diagnostic workbench web UI")
    parser.add_argument("--host", default="127.0.0.1",
                        help="workbench bind host (default 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8765,
                        help="workbench bind port (default 8765)")
    parser.add_argument("--diagnose-out", type=Path,
                        help="run the guided headless diagnosis and write the "
                             "session/evidence/correction bundle to this directory")
    repair_group = parser.add_mutually_exclusive_group()
    repair_group.add_argument("--candidate", type=Path,
                              help="JSON file with evidence, reason and replacement snapshots")
    repair_group.add_argument("--repair", type=Path,
                              help="Python file exporting repair(rows) for held-out validation")
    args = parser.parse_args()

    if args.diagnose_out is not None:
        from .workbench import run_guided_diagnosis
        summary = run_guided_diagnosis(args.diagnose_out)
        submission = summary["submission"]
        print(json.dumps({"submission": submission,
                          "outdir": summary["outdir"],
                          "artifacts": summary["artifacts"]},
                         ensure_ascii=False, indent=2))
        if not (submission["public_correction_accepted"]
                and submission["trace_correction_accepted"]):
            raise SystemExit(1)
        return

    if args.workbench:
        from .web import serve
        serve(host=args.host, port=args.port)
        return

    if args.stream and args.record_trace:
        parser.error("choose one trace mode")
    rows = (sample_published() if args.record_trace else
            replay(sample_trace()).rows() if args.stream else samples())
    if args.repair:
        module_path = args.repair.resolve()
        spec = importlib.util.spec_from_file_location("adc015_user_repair", module_path)
        if spec is None or spec.loader is None:
            parser.error("cannot load repair module")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        if not callable(getattr(module, "repair", None)):
            parser.error("repair module must export repair(rows)")
        visible = verify_repair(rows, module.repair)
        hidden_path = os.environ.get("ADC015_HELDOUT_PATH")
        if hidden_path:
            held_out = json.loads(Path(hidden_path).read_text())
            hidden_rows = tuple(snapshot_from_json(row) for row in held_out["rows"])
            hidden_expected = tuple(snapshot_from_json(row) for row in held_out["expected"])
            hidden = verify_repair(hidden_rows, module.repair, hidden_expected)
            hidden_status = "passed" if hidden["accepted"] else "failed"
        else:
            hidden_status = "not_configured"
        result = {"visible": visible, "hidden_status": hidden_status}
    elif args.candidate:
        candidate = json.loads(args.candidate.read_text())
        if not candidate.get("evidence") or not candidate.get("reason"):
            parser.error("candidate must include evidence and reason")
        replacements = tuple(snapshot_from_json(row) for row in candidate["replacements"])
        result = {"evidence": candidate["evidence"], "reason": candidate["reason"],
                  "verification": verify_correction(rows, replacements)}
    elif args.evidence:
        result = report(rows, args.node, args.window)
        if args.record_trace:
            result["provenance"] = reconcile(rows, sample_records())
    else:
        result = asdict(compare(rows, args.node, args.window)[0])
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
