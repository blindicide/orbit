import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from orbit.explain import explain, render
from orbit.predict import BranchSite
from orbit.runtime import MODES
from tests.helpers import TEXT, elf, exit_code
from tests.test_v11 import ENGINES, ROOT


class BranchPredictionTests(unittest.TestCase):
    def test_saturates_at_both_ends_and_scores_before_training(self):
        site = BranchSite()
        states = []
        for taken in (True, True, True, False, False, False, False, True, True):
            site.observe(taken, backward=False)
            states.append(site.counter)
        self.assertEqual(states, [2, 3, 3, 2, 1, 0, 0, 1, 2])
        self.assertEqual((site.branches, site.taken, site.static_misses, site.two_bit_misses), (9, 5, 5, 5))

    def test_profiles_committed_branches_by_guest_pc_only(self):
        # Five iterations: backward JNE goes TTTTN. A forward JE is taken;
        # the final JNE has the same target and fallthrough.
        image = elf(bytes.fromhex("b9 05 00 00 00 83 e9 01 75 fb 74 01 90 75 00") + exit_code())
        expected = {"branches": 6, "taken": 5, "static_misses": 2, "two_bit_misses": 3,
                    "ambiguous": 1, "sites": [
                        {"ip": TEXT + 8, "branches": 5, "taken": 4, "static_misses": 1, "two_bit_misses": 2},
                        {"ip": TEXT + 10, "branches": 1, "taken": 1, "static_misses": 1, "two_bit_misses": 1},
                    ]}
        for mode in MODES:
            for engine in ENGINES:
                with self.subTest(mode=mode, engine=engine):
                    normal = explain(image, mode=mode, engine=engine)
                    self.assertEqual(normal["exit_code"], 0)
                    profile = explain(image, mode=mode, engine=engine, predict_branches=True)
                    self.assertEqual(profile.pop("branch_prediction"), expected)
                    self.assertEqual(profile, normal)

    def test_budget_rollback_does_not_train(self):
        image = elf(bytes.fromhex("75 fe"))  # JNE to itself with initial ZF=0
        for engine in ENGINES:
            report = explain(image, engine=engine, predict_branches=True, max_orbit_steps=1)
            self.assertIsNotNone(report["failure"])
            self.assertEqual(report["branch_prediction"]["branches"], 0)
            self.assertIn("no scored branches", render(report))
            report = explain(image, engine=engine, predict_branches=True, max_guest_steps=1)
            p = report["branch_prediction"]
            self.assertEqual((p["branches"], p["taken"], p["static_misses"], p["two_bit_misses"]), (1, 1, 0, 1))

    def test_cli_opt_in(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "guest"
            path.write_bytes(elf(exit_code(7)))
            result = subprocess.run([sys.executable, "-B", "-m", "orbit", "explain", path, "--json",
                                     "--predict-branches"], cwd=ROOT, capture_output=True, timeout=5)
            self.assertEqual((result.returncode, result.stderr), (7, b""))
            self.assertEqual(json.loads(result.stdout)["branch_prediction"]["branches"], 0)
