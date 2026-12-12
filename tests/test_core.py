"""Core collapse-engine tests (CONTRACT.md slice A)."""

import copy
import unittest

from superposition import Branch, Request, collapse, score_branch
from superposition.model import evaluate_predicate


def branch(branch_id, priority, **kw):
    kw.setdefault("operation", "reserve_seat")
    kw.setdefault("params", {"class": branch_id})
    return Branch(branch_id=branch_id, priority=priority, **kw)


def contract_request(**overrides):
    data = {
        "request_id": "r1",
        "policy": "priority",
        "budget": 20.0,
        "branches": [
            {"branch_id": "first", "operation": "reserve_seat",
             "params": {"class": "first"}, "priority": 1, "amplitude": 0.9,
             "quality": 1.0, "cost": 3.0,
             "requires": {"seats.first": {">=": 1}}},
            {"branch_id": "economy", "operation": "reserve_seat",
             "params": {"class": "economy"}, "priority": 2, "amplitude": 0.6,
             "quality": 0.55, "cost": 1.0,
             "requires": {"seats.economy": {">=": 1}}},
        ],
    }
    data.update(overrides)
    return data


STATE = {"seats": {"first": 0, "economy": 5}}


def verdicts(result):
    return {e["branch_id"]: e for e in result["explanation"]}


class TestContractExample(unittest.TestCase):
    def test_contract_example_exactly(self):
        result = collapse(Request.from_dict(contract_request()), STATE)
        self.assertEqual(result["status"], "collapsed")
        self.assertEqual(result["collapsed_branch_id"], "economy")
        self.assertEqual(
            result["result"],
            {"operation": "reserve_seat", "params": {"class": "economy"},
             "simulated": True},
        )
        entries = verdicts(result)
        self.assertEqual(entries["first"]["verdict"], "pruned")
        self.assertEqual(entries["first"]["reason"],
                         "unsatisfied: seats.first >= 1")
        self.assertIsNone(entries["first"]["score"])
        self.assertEqual(entries["first"]["eval_cost"], 1.0)
        self.assertEqual(entries["economy"]["verdict"], "collapsed")
        self.assertEqual(entries["economy"]["reason"],
                         "highest-priority satisfiable branch")
        self.assertEqual(entries["economy"]["score"], -2.0)
        self.assertEqual(result["work"],
                         {"spent": 3.0, "wasted": 1.0, "evaluated": 2,
                          "pruned": 1})


class TestDeterminism(unittest.TestCase):
    def test_identical_input_identical_output(self):
        req = Request.from_dict(contract_request())
        first = collapse(req, copy.deepcopy(STATE))
        second = collapse(Request.from_dict(contract_request()),
                          copy.deepcopy(STATE))
        self.assertEqual(first, second)

    def test_shuffled_branch_order_same_winner_and_output(self):
        data = contract_request()
        shuffled = contract_request()
        shuffled["branches"] = list(reversed(data["branches"]))
        a = collapse(Request.from_dict(data), STATE)
        b = collapse(Request.from_dict(shuffled), STATE)
        self.assertEqual(a["collapsed_branch_id"], b["collapsed_branch_id"])
        self.assertEqual(a, b)  # explanation is in evaluation order

    def test_shuffled_best_fit_same_winner(self):
        branches = [
            branch("low", 1, quality=0.2),
            branch("high", 3, quality=0.9),
            branch("mid", 2, quality=0.5),
        ]
        for order in (branches, list(reversed(branches))):
            req = Request("r", list(order), policy="best_fit", budget=50)
            self.assertEqual(collapse(req, {})["collapsed_branch_id"], "high")


class TestPolicies(unittest.TestCase):
    def test_priority_respect(self):
        # Highest-priority satisfiable wins even with worse quality/cost.
        req = Request("r", [
            branch("first", 1, quality=0.1, amplitude=0.1, cost=5.0),
            branch("second", 2, quality=1.0, amplitude=1.0, cost=0.0),
        ], policy="priority", budget=50)
        result = collapse(req, {})
        self.assertEqual(result["collapsed_branch_id"], "first")
        self.assertEqual(verdicts(result)["second"]["reason"], "lower_priority")
        self.assertEqual(verdicts(result)["second"]["eval_cost"], 0.0)
        self.assertEqual(result["work"]["evaluated"], 1)

    def test_best_fit_picks_highest_quality(self):
        req = Request("r", [
            branch("a", 1, quality=0.4),
            branch("b", 2, quality=0.9),
        ], policy="best_fit", budget=50)
        result = collapse(req, {})
        self.assertEqual(result["collapsed_branch_id"], "b")
        entries = verdicts(result)
        self.assertEqual(entries["a"]["verdict"], "satisfiable_not_chosen")
        self.assertEqual(entries["a"]["score"], 0.4)
        self.assertEqual(entries["b"]["score"], 0.9)

    def test_weighted_score_formula_and_winner(self):
        b = branch("x", 1, amplitude=0.5, quality=0.8, cost=3.0)
        self.assertAlmostEqual(score_branch(b, "weighted"),
                               0.25 * 0.8 / 4.0)
        req = Request("r", [
            branch("flashy", 1, amplitude=1.0, quality=1.0, cost=9.0),
            branch("steady", 2, amplitude=0.9, quality=0.9, cost=0.0),
        ], policy="weighted", budget=50)
        # flashy: 1/10 = 0.1 ; steady: 0.81*0.9 = 0.729
        self.assertEqual(collapse(req, {})["collapsed_branch_id"], "steady")

    def test_tie_break_lower_priority_then_branch_id(self):
        req = Request("r", [
            branch("zeta", 2, quality=0.5),
            branch("alpha", 2, quality=0.5),
            branch("beta", 1, quality=0.5),
        ], policy="best_fit", budget=50)
        self.assertEqual(collapse(req, {})["collapsed_branch_id"], "beta")
        req2 = Request("r", [
            branch("zeta", 1, quality=0.5),
            branch("alpha", 1, quality=0.5),
        ], policy="best_fit", budget=50)
        self.assertEqual(collapse(req2, {})["collapsed_branch_id"], "alpha")


class TestPruningReasons(unittest.TestCase):
    def test_unsatisfied_missing_path_and_scalar(self):
        req = Request("r", [
            branch("a", 1, requires={"nope.deep": 3}),
            branch("b", 2, requires={"mode": "auto"}),
            branch("c", 3),
        ], budget=50)
        result = collapse(req, {"mode": "manual"})
        entries = verdicts(result)
        self.assertTrue(entries["a"]["reason"].startswith("unsatisfied: nope.deep"))
        self.assertEqual(entries["b"]["reason"], "unsatisfied: mode == 'auto'")
        self.assertEqual(result["collapsed_branch_id"], "c")

    def test_over_budget(self):
        # Satisfiable predicates, but eval (1) + cost (10) > budget (5).
        req = Request("r", [
            branch("pricey", 1, cost=10.0),
            branch("cheap", 2, cost=1.0),
        ], budget=5.0)
        result = collapse(req, {})
        entries = verdicts(result)
        self.assertEqual(entries["pricey"]["reason"], "over_budget")
        self.assertEqual(entries["pricey"]["eval_cost"], 1.0)
        self.assertEqual(result["collapsed_branch_id"], "cheap")
        self.assertLessEqual(result["work"]["spent"], 5.0)

    def test_budget_prunes_remaining_without_evaluation(self):
        req = Request("r", [
            branch("a", 1, requires={"x": 1}),
            branch("b", 2, requires={"x": 1}),
            branch("c", 3),
        ], budget=1.5)  # one evaluation fits, the second would exceed
        result = collapse(req, {"x": 0})
        entries = verdicts(result)
        self.assertTrue(entries["a"]["reason"].startswith("unsatisfied"))
        self.assertEqual(entries["b"]["reason"], "budget")
        self.assertEqual(entries["c"]["reason"], "budget")
        self.assertEqual(entries["b"]["eval_cost"], 0.0)
        self.assertEqual(result["status"], "no_collapse")
        self.assertEqual(result["work"]["evaluated"], 1)
        self.assertLessEqual(result["work"]["spent"], 1.5)

    def test_lower_priority(self):
        req = Request("r", [branch("a", 1), branch("b", 2), branch("c", 3)],
                      budget=50)
        result = collapse(req, {})
        entries = verdicts(result)
        self.assertEqual(entries["b"]["reason"], "lower_priority")
        self.assertEqual(entries["c"]["reason"], "lower_priority")
        self.assertEqual(result["work"]["pruned"], 2)
        self.assertEqual(result["work"]["wasted"], 0.0)

    def test_dominated_best_fit_and_weighted(self):
        for policy in ("best_fit", "weighted"):
            req = Request("r", [
                branch("best", 1, quality=0.9, amplitude=1.0, cost=0.0),
                branch("worse", 2, quality=0.5, amplitude=0.5, cost=0.0),
                branch("equal", 3, quality=0.9, amplitude=1.0, cost=0.0),
            ], policy=policy, budget=50)
            result = collapse(req, {})
            entries = verdicts(result)
            self.assertEqual(result["collapsed_branch_id"], "best", policy)
            self.assertEqual(entries["worse"]["reason"], "dominated", policy)
            # Equal score cannot beat the incumbent (tie-break order).
            self.assertEqual(entries["equal"]["reason"], "dominated", policy)
            self.assertEqual(entries["worse"]["eval_cost"], 0.0, policy)
            self.assertEqual(result["work"]["evaluated"], 1, policy)

    def test_not_dominated_when_it_could_beat_incumbent(self):
        req = Request("r", [
            branch("a", 1, quality=0.5),
            branch("b", 2, quality=0.6, requires={"x": 1}),
        ], policy="best_fit", budget=50)
        result = collapse(req, {"x": 0})
        self.assertEqual(result["collapsed_branch_id"], "a")
        self.assertTrue(verdicts(result)["b"]["reason"].startswith("unsatisfied"))
        self.assertEqual(result["work"]["evaluated"], 2)


class TestNoCollapseAndWork(unittest.TestCase):
    def test_no_collapse(self):
        req = Request("r", [
            branch("a", 1, requires={"x": {">": 10}}),
            branch("b", 2, requires={"y": 1}),
        ], budget=50)
        result = collapse(req, {"x": 1, "y": 2})
        self.assertEqual(result["status"], "no_collapse")
        self.assertIsNone(result["collapsed_branch_id"])
        self.assertIsNone(result["result"])
        # All evaluation work is wasted when nothing collapses.
        self.assertEqual(result["work"]["spent"], 2.0)
        self.assertEqual(result["work"]["wasted"], 2.0)
        self.assertEqual(result["work"]["pruned"], 2)

    def test_work_accounting_spent_and_wasted(self):
        req = Request("r", [
            branch("a", 1, quality=0.3, cost=2.0),
            branch("b", 2, quality=0.9, cost=4.0),
            branch("c", 3, quality=0.1),  # dominated, never evaluated
        ], policy="best_fit", budget=50)
        result = collapse(req, {})
        self.assertEqual(result["collapsed_branch_id"], "b")
        # spent = 2 evaluations + 4 execution; wasted = a's evaluation.
        self.assertEqual(result["work"]["spent"], 6.0)
        self.assertEqual(result["work"]["wasted"], 1.0)
        self.assertEqual(result["work"]["evaluated"], 2)
        self.assertEqual(result["work"]["pruned"], 1)

    def test_spent_never_exceeds_budget_with_incumbent(self):
        # Evaluating b would leave no room to execute incumbent a.
        req = Request("r", [
            branch("a", 1, quality=0.5, cost=8.0),
            branch("b", 2, quality=0.9, cost=0.0),
        ], policy="best_fit", budget=9.5)
        result = collapse(req, {})
        self.assertLessEqual(result["work"]["spent"], 9.5)
        self.assertEqual(result["collapsed_branch_id"], "a")
        self.assertEqual(verdicts(result)["b"]["reason"], "budget")


class TestOnlyCollapsedExecutes(unittest.TestCase):
    def test_handler_call_counts(self):
        calls = []

        def handler(params, state):
            calls.append(params["class"])
            return {"booked": params["class"]}

        req = Request("r", [
            branch("a", 1, quality=0.3),
            branch("b", 2, quality=0.9),
            branch("c", 3, quality=0.1),
        ], policy="best_fit", budget=50)
        result = collapse(req, {}, handlers={"reserve_seat": handler})
        self.assertEqual(calls, ["b"])  # exactly once, collapsed branch only
        self.assertEqual(result["result"], {"booked": "b"})

    def test_no_handler_simulated_and_no_collapse_no_call(self):
        calls = []
        req = Request("r", [branch("a", 1, requires={"x": 1})], budget=50)
        result = collapse(req, {"x": 0},
                          handlers={"reserve_seat": lambda p, s: calls.append(p)})
        self.assertEqual(result["status"], "no_collapse")
        self.assertEqual(calls, [])


class TestPredicates(unittest.TestCase):
    def test_all_operators(self):
        state = {"n": 5, "s": "auto", "nested": {"v": 2}}
        cases = [
            ("n", {">=": 5}, True), ("n", {">=": 6}, False),
            ("n", {"<=": 5}, True), ("n", {">": 4}, True),
            ("n", {"<": 5}, False), ("n", {"==": 5}, True),
            ("n", {"!=": 5}, False), ("n", {"in": [4, 5, 6]}, True),
            ("n", {"in": [1, 2]}, False), ("s", "auto", True),
            ("nested.v", 2, True), ("missing", 1, False),
            ("nested.missing", {">=": 0}, False),
            ("s", {">=": 1}, False),  # incomparable types: unsatisfied
        ]
        for path, predicate, expected in cases:
            self.assertEqual(evaluate_predicate(state, path, predicate),
                             expected, (path, predicate))


class TestValidation(unittest.TestCase):
    def assert_invalid(self, data):
        with self.assertRaises(ValueError):
            Request.from_dict(data)

    def test_request_validation(self):
        base = contract_request()
        for mutate in (
            lambda d: d.update(policy="random"),
            lambda d: d.update(budget=0),
            lambda d: d.update(budget=-1),
            lambda d: d.update(budget="lots"),
            lambda d: d.update(branches=[]),
            lambda d: d.update(request_id=""),
            lambda d: d.pop("request_id"),
            lambda d: d.pop("branches"),
            lambda d: d.update(surprise=1),
            lambda d: d["branches"].append(dict(d["branches"][0])),  # dup id
        ):
            data = copy.deepcopy(base)
            mutate(data)
            self.assert_invalid(data)

    def test_branch_validation(self):
        base = contract_request()
        for mutate in (
            lambda b: b.update(priority=0),
            lambda b: b.update(priority=1.5),
            lambda b: b.update(priority=True),
            lambda b: b.update(amplitude=1.5),
            lambda b: b.update(amplitude=-0.1),
            lambda b: b.update(quality=2),
            lambda b: b.update(cost=-1),
            lambda b: b.update(params=[1, 2]),
            lambda b: b.update(requires={"x": {"~=": 1}}),
            lambda b: b.update(requires={"x": {">=": 1, "<=": 2}}),
            lambda b: b.update(requires={"x": {"in": 5}}),
            lambda b: b.pop("branch_id"),
            lambda b: b.pop("operation"),
            lambda b: b.update(branch_id=""),
        ):
            data = copy.deepcopy(base)
            mutate(data["branches"][0])
            self.assert_invalid(data)

    def test_branch_count_limit(self):
        data = contract_request()
        data["branches"] = [
            {"branch_id": "b%d" % i, "operation": "op", "priority": i + 1}
            for i in range(17)
        ]
        self.assert_invalid(data)
        data["branches"] = data["branches"][:16]
        Request.from_dict(data)  # 16 is allowed

    def test_round_trip_dict(self):
        req = Request.from_dict(contract_request())
        self.assertEqual(Request.from_dict(req.to_dict()).to_dict(),
                         req.to_dict())
        b = req.branches[0]
        self.assertEqual(Branch.from_dict(b.to_dict()).to_dict(), b.to_dict())

    def test_defaults(self):
        req = Request.from_dict({
            "request_id": "r",
            "branches": [{"branch_id": "a", "operation": "op"}],
        })
        self.assertEqual(req.policy, "priority")
        self.assertGreater(req.budget, 0)
        self.assertEqual(req.branches[0].priority, 1)


if __name__ == "__main__":
    unittest.main()
