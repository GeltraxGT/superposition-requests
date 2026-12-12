"""Slice B benchmark tests: determinism, invariants, work accounting, CLI."""

import importlib.util
import subprocess
import sys
import unittest
from pathlib import Path

from bench.benchmark import (
    make_scenario,
    run_benchmark,
    sequential_fallback,
    simulate_collapse,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


def row_for(report, branch_count, availability, rtt_ms):
    for row in report["results"]:
        if (row["branch_count"] == branch_count
                and row["first_choice_availability"] == availability
                and row["rtt_ms"] == rtt_ms):
            return row
    raise AssertionError("row not found")


class SimulatorTests(unittest.TestCase):
    def test_priority_prunes_lower_priority_unevaluated(self):
        request = make_scenario(4)
        state = {"seats": {"b1": 0, "b2": 1, "b3": 1, "b4": 1}}
        result = simulate_collapse(request, state)
        self.assertEqual(result["status"], "collapsed")
        self.assertEqual(result["collapsed_branch_id"], "b2")
        verdicts = {e["branch_id"]: e for e in result["explanation"]}
        self.assertEqual(verdicts["b1"]["verdict"], "pruned")
        self.assertIn("unsatisfied", verdicts["b1"]["reason"])
        self.assertEqual(verdicts["b3"]["reason"], "lower_priority")
        self.assertEqual(verdicts["b3"]["eval_cost"], 0.0)
        # spent = 2 evaluations + 1.0 execution; wasted = b1's evaluation
        self.assertEqual(result["work"]["spent"], 3.0)
        self.assertEqual(result["work"]["wasted"], 1.0)
        self.assertEqual(result["work"]["evaluated"], 2)

    def test_no_collapse_wastes_every_evaluation(self):
        request = make_scenario(3)
        state = {"seats": {"b1": 0, "b2": 0, "b3": 0}}
        result = simulate_collapse(request, state)
        self.assertEqual(result["status"], "no_collapse")
        self.assertIsNone(result["collapsed_branch_id"])
        self.assertIsNone(result["result"])
        self.assertEqual(result["work"]["spent"], 3.0)
        self.assertEqual(result["work"]["wasted"], 3.0)

    def test_budget_prunes_remaining_unevaluated(self):
        request = make_scenario(4)
        request["budget"] = 1.5  # one evaluation, then budget is exhausted
        state = {"seats": {"b1": 0, "b2": 1, "b3": 1, "b4": 1}}
        result = simulate_collapse(request, state)
        reasons = {e["branch_id"]: e["reason"] for e in result["explanation"]}
        self.assertEqual(reasons["b2"], "budget")
        self.assertEqual(result["status"], "no_collapse")

    def test_over_budget_branch_is_pruned(self):
        request = make_scenario(2)
        request["branches"][0]["cost"] = 50.0
        request["budget"] = 10.0
        state = {"seats": {"b1": 1, "b2": 1}}
        result = simulate_collapse(request, state)
        reasons = {e["branch_id"]: e["reason"] for e in result["explanation"]}
        self.assertEqual(reasons["b1"], "over_budget")
        self.assertEqual(result["collapsed_branch_id"], "b2")

    def test_best_fit_dominated_pruning(self):
        request = make_scenario(3, policy="best_fit")
        state = {"seats": {"b1": 1, "b2": 1, "b3": 1}}
        result = simulate_collapse(request, state)
        # b1 has the highest quality; b2/b3 cannot beat it, never evaluated.
        self.assertEqual(result["collapsed_branch_id"], "b1")
        reasons = {e["branch_id"]: e["reason"] for e in result["explanation"]}
        self.assertEqual(reasons["b2"], "dominated")
        self.assertEqual(result["work"]["evaluated"], 1)
        self.assertEqual(result["work"]["wasted"], 0.0)

    def test_simulator_is_deterministic(self):
        request = make_scenario(8, policy="weighted")
        state = {"seats": {f"b{i}": i % 2 for i in range(1, 9)}}
        self.assertEqual(simulate_collapse(request, state),
                         simulate_collapse(request, state))


class SequentialModelTests(unittest.TestCase):
    def test_attempts_until_first_satisfiable(self):
        request = make_scenario(4)
        state = {"seats": {"b1": 0, "b2": 0, "b3": 1, "b4": 1}}
        outcome = sequential_fallback(request, state)
        self.assertEqual(outcome["round_trips"], 3)
        self.assertEqual(outcome["collapsed_branch_id"], "b3")
        self.assertEqual(outcome["server_work"], 4.0)  # 3 evals + execution
        self.assertEqual(outcome["wasted_work"], 2.0)  # failed attempts

    def test_all_unavailable_tries_every_branch(self):
        request = make_scenario(4)
        state = {"seats": {f"b{i}": 0 for i in range(1, 5)}}
        outcome = sequential_fallback(request, state)
        self.assertEqual(outcome["round_trips"], 4)
        self.assertFalse(outcome["success"])
        self.assertEqual(outcome["wasted_work"], 4.0)


class BenchmarkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.report = run_benchmark(trials=400)

    def test_deterministic(self):
        self.assertEqual(run_benchmark(trials=400), self.report)

    def test_report_shape(self):
        report = self.report
        self.assertIn(report["engine"], ("real", "simulator"))
        self.assertEqual(len(report["results"]), 3 * 3 * 3)
        self.assertTrue(report["honest_reading"])
        for row in report["results"]:
            for strategy in ("sequential", "superposition"):
                for metric in ("round_trips", "latency_ms", "server_work",
                               "wasted_work", "success_rate"):
                    self.assertIn(metric, row[strategy])

    def test_round_trip_invariants(self):
        for row in self.report["results"]:
            self.assertEqual(row["superposition"]["round_trips"], 1)
            self.assertGreaterEqual(row["sequential"]["round_trips"], 1)
            self.assertLessEqual(
                row["sequential"]["round_trips"], row["branch_count"])

    def test_sequential_trips_grow_as_first_choice_gets_scarcer(self):
        scarce = row_for(self.report, 8, 0.2, 50)["sequential"]["round_trips"]
        plentiful = row_for(self.report, 8, 0.9, 50)["sequential"]["round_trips"]
        self.assertGreater(scarce, plentiful)

    def test_superposition_latency_wins_at_high_rtt(self):
        row = row_for(self.report, 8, 0.2, 150)
        self.assertLess(row["superposition"]["latency_ms"],
                        row["sequential"]["latency_ms"])

    def test_wasted_work_accounting_sanity(self):
        for row in self.report["results"]:
            for strategy in ("sequential", "superposition"):
                metrics = row[strategy]
                self.assertGreaterEqual(metrics["wasted_work"], 0.0)
                self.assertLessEqual(metrics["wasted_work"],
                                     metrics["server_work"])
                self.assertGreaterEqual(metrics["success_rate"], 0.0)
                self.assertLessEqual(metrics["success_rate"], 1.0)
            # Same winner either way under priority policy.
            self.assertEqual(row["sequential"]["success_rate"],
                             row["superposition"]["success_rate"])

    def test_priority_policy_work_parity(self):
        # Contract pruning evaluates exactly what sequential attempts:
        # server and wasted work match; only round trips differ.
        for row in self.report["results"]:
            self.assertAlmostEqual(row["sequential"]["server_work"],
                                   row["superposition"]["server_work"],
                                   places=3)
            self.assertAlmostEqual(row["sequential"]["wasted_work"],
                                   row["superposition"]["wasted_work"],
                                   places=3)

    def test_weighted_policy_shows_speculative_waste(self):
        comparison = {row["policy"]: row
                      for row in self.report["policy_comparison"]}
        weighted = comparison["weighted"]
        # No branch is dominated, so the server evaluates all 8 while a
        # sequential client stops early: more wasted work, 1 round trip.
        self.assertGreater(weighted["superposition"]["wasted_work"],
                           weighted["sequential"]["wasted_work"])
        self.assertEqual(weighted["superposition"]["round_trips"], 1)


class CliTests(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, str(REPO_ROOT / "bin" / "superpose"), *args],
            capture_output=True, text=True, timeout=60,
        )

    def test_demo_exits_zero_and_explains(self):
        proc = self.run_cli("demo")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("collapsed", proc.stdout)
        self.assertIn("explanation", proc.stdout)

    def test_no_command_is_usage_error(self):
        self.assertEqual(self.run_cli().returncode, 2)

    def test_unknown_command_is_usage_error(self):
        self.assertEqual(self.run_cli("explode").returncode, 2)

    def test_serve_without_slice_a_server_is_clear_error(self):
        if importlib.util.find_spec("superposition.server") is not None:
            self.skipTest("slice A server present; serve would block")
        proc = self.run_cli("serve")
        self.assertEqual(proc.returncode, 1)
        self.assertIn("slice A", proc.stderr)


if __name__ == "__main__":
    unittest.main()
