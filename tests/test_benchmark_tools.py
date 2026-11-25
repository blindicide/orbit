import copy
import unittest

from tools.compare_modes import combine, comparison_markdown


def report(mode="reference", wall=200, total=100):
    return {
        "translation_mode": mode,
        "workload": {"sha256": "workload"},
        "implementation_sha256": "implementation",
        "outcome": {"exit_code": 0, "stdout_sha256": "stdout", "stderr_sha256": "stderr"},
        "samples": [{"process_wall_ns": wall, "timings": {"total_ns": total},
                     "guest_instructions": 10, "orbit_instructions": 30,
                     "dispatches": 10, "flag_evaluations": 6}],
        "native_samples_ns": [10],
        "native_cpu_samples_ns": [{"user_ns": 1, "system_ns": 2}],
    }


class BenchmarkToolTests(unittest.TestCase):
    def test_combines_raw_observations_and_recomputes_medians(self):
        result = combine([report(wall=200, total=100), report(wall=400, total=200)], warmup=1)
        self.assertEqual(result["runs"], 2)
        self.assertEqual(result["warmup"], 1)
        self.assertEqual(result["pipeline"]["total_ns"]["median_ns"], 150)
        self.assertEqual(result["orbit_process_wall"]["median_ns"], 300)
        self.assertEqual(result["native_samples_ns"], [10, 10])
        self.assertEqual(result["process_wall_ratio"], 30)

    def test_rejects_changed_identity_or_mode(self):
        for key, value in (("translation_mode", "lazy"), ("outcome", {"exit_code": 1}),
                           ("workload", {"sha256": "different"}), ("implementation_sha256", "different")):
            changed = report()
            changed[key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                combine([report(), changed], 0)

    def test_comparison_is_derived_and_rejects_mismatched_workloads(self):
        modes = {mode: combine([report(mode, total=total)], 0)
                 for mode, total in (("reference", 100), ("lazy", 50), ("optimized", 25))}
        table = comparison_markdown({"test": modes})
        self.assertIn("2.00x", table)
        self.assertIn("4.00x", table)
        changed = copy.deepcopy(modes)
        changed["optimized"]["workload"]["sha256"] = "different"
        with self.assertRaises(ValueError):
            comparison_markdown({"test": changed})

    def test_rejects_nondeterministic_counts(self):
        modes = {mode: combine([report(mode), report(mode)], 0)
                 for mode in ("reference", "lazy", "optimized")}
        modes["lazy"]["samples"][1]["guest_instructions"] += 1
        with self.assertRaises(ValueError):
            comparison_markdown({"test": modes})
