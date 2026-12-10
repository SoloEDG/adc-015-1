import json
import subprocess
import sys
import unittest
from dataclasses import replace

from adc015.diagnose import compare
from adc015.provenance import (RequestRecord, materialize, reconcile,
                               sample_published, sample_records)


class ProvenanceTests(unittest.TestCase):
    def test_request_reference_exposes_hidden_invariant_mismatch(self):
        records = sample_records()
        published = sample_published()
        self.assertEqual(compare(published)[1], ())
        result = reconcile(published, records)
        self.assertEqual(result["duplicate_request_ids"], ())
        self.assertEqual(len(result["differences"]), 1)
        self.assertEqual(reconcile(materialize(records), records)["differences"], {})

    def test_duplicate_request_identity_and_latency_range(self):
        first = RequestRecord("same", "a", "early", 0, 1, 5)
        second = replace(first, node="b", window="later")
        self.assertEqual(reconcile(materialize((first, second)), (first, second))
                         ["duplicate_request_ids"], ("same",))
        with self.assertRaises(ValueError):
            materialize((replace(first, latency_ms=1001),))

    def test_initial_trace_output_does_not_name_source(self):
        command = [sys.executable, "-m", "adc015", "--record-trace"]
        initial = json.loads(subprocess.run(command, capture_output=True, text=True,
                                            check=True).stdout)
        self.assertEqual(set(initial), {"requests", "latency_total_ms",
                                        "boundaries_ms", "cumulative"})
        detailed = json.loads(subprocess.run(command + ["--evidence"],
                                            capture_output=True, text=True, check=True).stdout)
        self.assertIn("provenance", detailed)
        self.assertEqual(len(detailed["provenance"]["differences"]), 1)


if __name__ == "__main__":
    unittest.main()
