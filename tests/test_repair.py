import json
import os
import subprocess
import sys
import tempfile
import unittest
from dataclasses import asdict
from pathlib import Path

from adc015.evidence import verify_repair
from adc015.snapshots import Snapshot


class RepairTests(unittest.TestCase):
    def test_reference_checks_values_and_identity(self):
        bad = Snapshot("node", "later", 5, 100, (1, 4, 3, 5))
        good = Snapshot("node", "later", 5, 100, (1, 3, 4, 5))
        self.assertTrue(verify_repair((bad,), lambda rows: (good,), (good,))["accepted"])
        self.assertFalse(verify_repair((bad,), lambda rows: (good,), (bad,))["accepted"])
        plausible_but_wrong = Snapshot("node", "later", 5, 110, (1, 3, 4, 5))
        self.assertFalse(verify_repair((bad,), lambda rows: (plausible_but_wrong,),
                                       (good,))["accepted"])
        changed_identity = Snapshot("other", "later", 5, 100, (1, 3, 4, 5))
        self.assertFalse(verify_repair((bad,), lambda rows: (changed_identity,))["accepted"])

    def test_cli_checks_private_fixture_without_exposing_rows(self):
        bad = Snapshot("private", "11:00", 5, 100, (1, 4, 3, 5))
        good = Snapshot("private", "11:00", 5, 100, (1, 3, 4, 5))
        with tempfile.TemporaryDirectory() as temp_dir:
            temporary = Path(temp_dir)
            module = temporary / "repair.py"
            module.write_text("from dataclasses import replace\n"
                              "def repair(rows):\n"
                              "    return tuple(replace(row, cumulative=(row.cumulative[0], "
                              "row.cumulative[2], row.cumulative[1], row.cumulative[3])) "
                              "if row.cumulative[1] > row.cumulative[2] else row for row in rows)\n")
            fixture = temporary / "held-out.json"
            fixture.write_text(json.dumps({"rows": [asdict(bad)], "expected": [asdict(good)]}))
            env = os.environ.copy()
            env["ADC015_HELDOUT_PATH"] = str(fixture)
            result = subprocess.run([sys.executable, "-m", "adc015", "--repair", str(module)],
                                    env=env, capture_output=True, text=True, check=True)
            output = json.loads(result.stdout)
            self.assertEqual(output["hidden_status"], "passed")
            self.assertTrue(output["visible"]["accepted"])
            self.assertNotIn("private", result.stdout)


if __name__ == "__main__":
    unittest.main()
