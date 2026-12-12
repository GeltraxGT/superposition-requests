"""Benchmark: superposition requests vs a sequential fallback chain.

Deterministic simulation (seeded RNG). One superposition request carries
2/4/8 branches in priority order; the first choice is available with
probability 0.9/0.5/0.2, each fallback independently with probability 0.5.
Simulated RTT is 5/50/150 ms; server processing is charged 1 ms per work
unit on top of round trips. Metrics per strategy: round_trips, latency_ms,
server_work, wasted_work (means over trials), plus success_rate.

Work accounting follows CONTRACT.md:
- Evaluating a branch (checking its requires) costs 1.0 work unit.
- Executing the collapsed branch costs its declared ``cost`` (1.0 here).
- Wasted work is evaluation spent on branches that did not collapse.

Sequential model: the client tries branches in priority order, paying
1 round trip + 1 evaluation unit per attempt until one is satisfiable,
then the execution cost. Superposition model: 1 round trip; the server
evaluates with contract pruning (priority policy: once a satisfiable
branch is found, later branches are pruned "lower_priority" unevaluated).

If the real slice-A engine (``superposition.collapse``) is importable and
answers a probe request with the contract's result shape, it is used for
the superposition side; otherwise a contract-faithful simulator in this
file is used. ``results.json`` records which one ran ("engine" field).

Honest reading: superposition always costs exactly 1 round trip, so its
latency advantage grows with RTT and with how often the first choice is
unavailable. Under the priority policy, contract pruning means the server
evaluates exactly the branches a sequential client would have attempted,
so server work (and wasted work) is at parity -- the round trips are
saved for free. The speculative-work trade-off appears under
best_fit/weighted policies when a later branch's declared score can still
beat the incumbent: the server must evaluate branches a sequential client
would never have tried (see "policy_comparison" in results.json). When
the first choice is usually available, sequential fallback wastes the
least server work of any strategy that speculates.

Run: python3 bench/benchmark.py   (prints a table, writes bench/results.json)
"""

from __future__ import annotations

import importlib
import json
import random
import sys
from pathlib import Path
from typing import Any, Callable, Optional

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

SEED = 20261212
TRIALS = 2000
BRANCH_COUNTS = (2, 4, 8)
FIRST_CHOICE_AVAILABILITY = (0.9, 0.5, 0.2)
FALLBACK_AVAILABILITY = 0.5
RTT_MS = (5, 50, 150)
WORK_MS = 1.0  # simulated server processing time per work unit
EVAL_COST = 1.0
EXECUTION_COST = 1.0
BUDGET = 100.0


# --------------------------------------------------------------------------
# Contract-faithful simulator (used when the real engine is unavailable)
# --------------------------------------------------------------------------

def _lookup(state: dict, dotted_path: str) -> tuple[bool, Any]:
    node: Any = state
    for part in dotted_path.split("."):
        if not isinstance(node, dict) or part not in node:
            return False, None
        node = node[part]
    return True, node


def _predicate_holds(actual: Any, predicate: Any) -> bool:
    if not isinstance(predicate, dict):
        return actual == predicate
    (op, expected), = predicate.items()
    try:
        if op == ">=":
            return actual >= expected
        if op == "<=":
            return actual <= expected
        if op == ">":
            return actual > expected
        if op == "<":
            return actual < expected
        if op == "==":
            return actual == expected
        if op == "!=":
            return actual != expected
        if op == "in":
            return actual in expected
    except TypeError:
        return False
    return False


def _score(policy: str, branch: dict) -> float:
    if policy == "priority":
        return -float(branch["priority"])
    if policy == "best_fit":
        return float(branch["quality"])
    # weighted: amplitude^2 * quality / (1 + cost), Born-rule flavour
    return float(branch["amplitude"]) ** 2 * float(branch["quality"]) / (
        1.0 + float(branch["cost"])
    )


def simulate_collapse(request: dict, state: dict) -> dict:
    """Collapse per CONTRACT.md semantics; no handler registry (simulated)."""
    policy = request.get("policy", "priority")
    budget = float(request.get("budget", BUDGET))
    branches = sorted(
        request["branches"], key=lambda b: (b["priority"], b["branch_id"])
    )

    spent = 0.0
    evaluated = 0
    explanation: dict[str, dict] = {}
    incumbent: Optional[dict] = None
    incumbent_score: Optional[float] = None
    budget_exhausted = False

    for branch in branches:
        branch_id = branch["branch_id"]
        if budget_exhausted or spent + EVAL_COST > budget:
            budget_exhausted = True
            explanation[branch_id] = {
                "branch_id": branch_id, "verdict": "pruned",
                "reason": "budget", "score": None, "eval_cost": 0.0,
            }
            continue
        if policy == "priority" and incumbent is not None:
            explanation[branch_id] = {
                "branch_id": branch_id, "verdict": "pruned",
                "reason": "lower_priority", "score": None, "eval_cost": 0.0,
            }
            continue
        if policy in ("best_fit", "weighted") and incumbent_score is not None:
            if _score(policy, branch) <= incumbent_score:
                explanation[branch_id] = {
                    "branch_id": branch_id, "verdict": "pruned",
                    "reason": "dominated", "score": None, "eval_cost": 0.0,
                }
                continue

        spent += EVAL_COST
        evaluated += 1
        unsatisfied = None
        for path, predicate in branch.get("requires", {}).items():
            found, actual = _lookup(state, path)
            if not found or not _predicate_holds(actual, predicate):
                if isinstance(predicate, dict):
                    (op, value), = predicate.items()
                    unsatisfied = f"unsatisfied: {path} {op} {value}"
                else:
                    unsatisfied = f"unsatisfied: {path} == {predicate}"
                break
        if unsatisfied is not None:
            explanation[branch_id] = {
                "branch_id": branch_id, "verdict": "pruned",
                "reason": unsatisfied, "score": None, "eval_cost": EVAL_COST,
            }
            continue
        if spent + float(branch["cost"]) > budget:
            explanation[branch_id] = {
                "branch_id": branch_id, "verdict": "pruned",
                "reason": "over_budget", "score": None, "eval_cost": EVAL_COST,
            }
            continue

        score = _score(policy, branch)
        explanation[branch_id] = {
            "branch_id": branch_id, "verdict": "satisfiable_not_chosen",
            "reason": "satisfiable", "score": score, "eval_cost": EVAL_COST,
        }
        # Winner: highest score; ties by lower priority, then branch_id.
        # Evaluation order already is priority/branch_id ascending, so a
        # strictly greater score is the only way to displace the incumbent.
        if incumbent_score is None or score > incumbent_score:
            incumbent, incumbent_score = branch, score

    collapsed_id = None
    result = None
    if incumbent is not None:
        collapsed_id = incumbent["branch_id"]
        spent += float(incumbent["cost"])
        entry = explanation[collapsed_id]
        entry["verdict"] = "collapsed"
        entry["reason"] = (
            "highest-priority satisfiable branch"
            if policy == "priority"
            else "highest-scoring satisfiable branch"
        )
        result = {
            "operation": incumbent["operation"],
            "params": incumbent.get("params", {}),
            "simulated": True,
        }

    wasted = sum(
        entry["eval_cost"]
        for entry in explanation.values()
        if entry["verdict"] != "collapsed"
    )
    pruned = sum(1 for e in explanation.values() if e["verdict"] == "pruned")
    return {
        "request_id": request.get("request_id"),
        "status": "collapsed" if incumbent is not None else "no_collapse",
        "policy": policy,
        "collapsed_branch_id": collapsed_id,
        "result": result,
        "explanation": [explanation[b["branch_id"]] for b in branches],
        "work": {
            "spent": spent,
            "wasted": wasted,
            "evaluated": evaluated,
            "pruned": pruned,
        },
    }


# --------------------------------------------------------------------------
# Real-engine detection (slice A), with a shape-checked probe
# --------------------------------------------------------------------------

def _probe_engine() -> Optional[Callable[[dict, dict], dict]]:
    """Return an adapter for the real collapse engine, or None.

    The engine's exact signature is slice A's to define, so candidate
    entry points are probed with a known request and only trusted if the
    answer has the contract's result shape. Any failure falls back to
    the simulator; integration pins this to the real engine.
    """
    try:
        module = importlib.import_module("superposition.collapse")
    except Exception:
        return None
    probe_request = {
        "request_id": "probe",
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
    probe_state = {"seats": {"first": 0, "economy": 4}}

    def shape_ok(result: Any) -> bool:
        return (
            isinstance(result, dict)
            and result.get("status") == "collapsed"
            and result.get("collapsed_branch_id") == "economy"
            and isinstance(result.get("work"), dict)
            and isinstance(result["work"].get("spent"), (int, float))
            and isinstance(result["work"].get("wasted"), (int, float))
        )

    for name in ("collapse", "collapse_request", "run_collapse"):
        fn = getattr(module, name, None)
        if not callable(fn):
            continue
        adapter = _make_adapter(fn, probe_request, probe_state, shape_ok)
        if adapter is not None:
            return adapter
    return None


def _make_adapter(fn, probe_request, probe_state, shape_ok):
    # Determine which call shape the engine accepts, once, by re-probing.
    shapes = [
        lambda req, st: fn(req, st),
        lambda req, st: fn(req, state=st),
        lambda req, st: fn({**req, "state": st}),
    ]
    for shape in shapes:
        try:
            if shape_ok(shape(probe_request, probe_state)):
                return shape
        except Exception:
            continue
    return None


# --------------------------------------------------------------------------
# Scenario generation and the two strategies
# --------------------------------------------------------------------------

def make_scenario(branch_count: int, policy: str = "priority") -> dict:
    """A fallback chain: branch i needs seats.b<i> >= 1."""
    branches = []
    for i in range(branch_count):
        branches.append({
            "branch_id": f"b{i + 1}",
            "operation": "reserve_seat",
            "params": {"choice": i + 1},
            "priority": i + 1,
            "amplitude": round(0.95 - 0.08 * i, 4),
            "quality": round(1.0 - 0.09 * i, 4),
            "cost": EXECUTION_COST,
            "requires": {f"seats.b{i + 1}": {">=": 1}},
        })
    return {
        "request_id": "bench",
        "policy": policy,
        "budget": BUDGET,
        "branches": branches,
    }


def draw_state(rng: random.Random, branch_count: int,
               first_choice_availability: float) -> dict:
    seats = {}
    for i in range(branch_count):
        p = first_choice_availability if i == 0 else FALLBACK_AVAILABILITY
        seats[f"b{i + 1}"] = 1 if rng.random() < p else 0
    return {"seats": seats}


def sequential_fallback(request: dict, state: dict) -> dict:
    """Client tries branches in priority order, one round trip each."""
    branches = sorted(
        request["branches"], key=lambda b: (b["priority"], b["branch_id"])
    )
    round_trips = 0
    server_work = 0.0
    wasted = 0.0
    for branch in branches:
        round_trips += 1
        server_work += EVAL_COST
        satisfiable = all(
            _lookup(state, path)[0]
            and _predicate_holds(_lookup(state, path)[1], predicate)
            for path, predicate in branch.get("requires", {}).items()
        )
        if satisfiable:
            server_work += float(branch["cost"])
            return {
                "round_trips": round_trips,
                "server_work": server_work,
                "wasted_work": wasted,
                "success": True,
                "collapsed_branch_id": branch["branch_id"],
            }
        wasted += EVAL_COST
    return {
        "round_trips": round_trips,
        "server_work": server_work,
        "wasted_work": wasted,
        "success": False,
        "collapsed_branch_id": None,
    }


def _mean(rows: list[dict], key: str) -> float:
    return sum(row[key] for row in rows) / len(rows)


def _summarize(rows: list[dict], rtt_ms: float) -> dict:
    round_trips = _mean(rows, "round_trips")
    server_work = _mean(rows, "server_work")
    return {
        "round_trips": round(round_trips, 4),
        "latency_ms": round(round_trips * rtt_ms + server_work * WORK_MS, 4),
        "server_work": round(server_work, 4),
        "wasted_work": round(_mean(rows, "wasted_work"), 4),
        "success_rate": round(_mean(rows, "success"), 4),
    }


def run_benchmark(trials: int = TRIALS, seed: int = SEED) -> dict:
    engine = _probe_engine()
    collapse_fn = engine if engine is not None else simulate_collapse
    engine_name = "real" if engine is not None else "simulator"

    results = []
    for branch_count in BRANCH_COUNTS:
        for availability in FIRST_CHOICE_AVAILABILITY:
            # One seeded outcome stream per (branch_count, availability);
            # RTT only scales latency, so rows across RTT stay comparable.
            rng = random.Random(
                seed + branch_count * 1000 + int(availability * 100)
            )
            request = make_scenario(branch_count, policy="priority")
            seq_rows, sup_rows = [], []
            for _ in range(trials):
                state = draw_state(rng, branch_count, availability)
                seq_rows.append(sequential_fallback(request, state))
                outcome = collapse_fn(request, state)
                sup_rows.append({
                    "round_trips": 1,
                    "server_work": float(outcome["work"]["spent"]),
                    "wasted_work": float(outcome["work"]["wasted"]),
                    "success": outcome["status"] == "collapsed",
                })
            for rtt_ms in RTT_MS:
                results.append({
                    "branch_count": branch_count,
                    "first_choice_availability": availability,
                    "rtt_ms": rtt_ms,
                    "sequential": _summarize(seq_rows, rtt_ms),
                    "superposition": _summarize(sup_rows, rtt_ms),
                })

    return {
        "engine": engine_name,
        "engine_note": (
            "superposition.collapse (slice A) answered the probe; real engine used"
            if engine_name == "real"
            else "superposition.collapse not importable on this branch; "
                 "contract-faithful simulator in bench/benchmark.py used"
        ),
        "seed": seed,
        "trials_per_config": trials,
        "config": {
            "branch_counts": list(BRANCH_COUNTS),
            "first_choice_availability": list(FIRST_CHOICE_AVAILABILITY),
            "fallback_availability": FALLBACK_AVAILABILITY,
            "rtt_ms": list(RTT_MS),
            "work_ms_per_unit": WORK_MS,
            "eval_cost": EVAL_COST,
            "execution_cost": EXECUTION_COST,
            "policy": "priority",
        },
        "results": results,
        "policy_comparison": _policy_comparison(collapse_fn, trials, seed),
        "honest_reading": (
            "Superposition always costs 1 round trip; its latency win grows "
            "with RTT and with first-choice unavailability. Under priority "
            "policy, contract pruning evaluates exactly the branches a "
            "sequential client would attempt, so server and wasted work are "
            "at parity. Speculative waste appears under best_fit/weighted "
            "when a later branch can still outscore the incumbent (see "
            "policy_comparison): there the server evaluates branches a "
            "sequential client would never try, trading server work for "
            "round trips. When the first choice is usually available, "
            "sequential fallback wastes the least server work."
        ),
    }


def _policy_comparison(collapse_fn, trials: int, seed: int) -> list[dict]:
    """Where speculative work actually shows up: weighted policy, 8 branches.

    Fallbacks are cheaper to execute, so their weighted score
    (amplitude^2 * quality / (1 + cost)) keeps rising down the chain and
    no branch is dominated: the server evaluates all 8 before collapsing,
    while a sequential client stops at the first satisfiable one.
    """
    branch_count, availability, rtt_ms = 8, 0.5, 50
    rows = []
    for policy in ("priority", "weighted"):
        request = make_scenario(branch_count, policy=policy)
        if policy == "weighted":
            for i, branch in enumerate(request["branches"]):
                branch["amplitude"] = 0.8
                branch["quality"] = round(1.0 - 0.05 * i, 4)
                branch["cost"] = round(max(0.25, 4.0 - 0.75 * i), 4)
        rng = random.Random(seed + 777)
        seq_rows, sup_rows = [], []
        for _ in range(trials):
            state = draw_state(rng, branch_count, availability)
            seq_rows.append(sequential_fallback(request, state))
            outcome = collapse_fn(request, state)
            sup_rows.append({
                "round_trips": 1,
                "server_work": float(outcome["work"]["spent"]),
                "wasted_work": float(outcome["work"]["wasted"]),
                "success": outcome["status"] == "collapsed",
            })
        rows.append({
            "policy": policy,
            "branch_count": branch_count,
            "first_choice_availability": availability,
            "rtt_ms": rtt_ms,
            "sequential": _summarize(seq_rows, rtt_ms),
            "superposition": _summarize(sup_rows, rtt_ms),
        })
    return rows


def print_table(report: dict) -> None:
    print(f"engine: {report['engine']}  seed: {report['seed']}  "
          f"trials/config: {report['trials_per_config']}")
    header = (
        f"{'branches':>8} {'p(first)':>8} {'rtt':>5} | "
        f"{'seq trips':>9} {'sup trips':>9} | "
        f"{'seq ms':>8} {'sup ms':>8} | "
        f"{'seq work':>8} {'sup work':>8} | "
        f"{'seq waste':>9} {'sup waste':>9} | {'success':>7}"
    )
    print(header)
    print("-" * len(header))
    for row in report["results"]:
        seq, sup = row["sequential"], row["superposition"]
        print(
            f"{row['branch_count']:>8} {row['first_choice_availability']:>8} "
            f"{row['rtt_ms']:>5} | "
            f"{seq['round_trips']:>9.3f} {sup['round_trips']:>9.3f} | "
            f"{seq['latency_ms']:>8.1f} {sup['latency_ms']:>8.1f} | "
            f"{seq['server_work']:>8.3f} {sup['server_work']:>8.3f} | "
            f"{seq['wasted_work']:>9.3f} {sup['wasted_work']:>9.3f} | "
            f"{sup['success_rate']:>7.3f}"
        )
    print()
    print("policy comparison (8 branches, p(first)=0.5, rtt=50ms; "
          "weighted fallbacks are cheaper, so none is dominated):")
    for row in report["policy_comparison"]:
        seq, sup = row["sequential"], row["superposition"]
        print(
            f"  {row['policy']:>8}: seq {seq['round_trips']:.3f} trips / "
            f"{seq['server_work']:.3f} work / {seq['wasted_work']:.3f} wasted"
            f"  vs  sup {sup['round_trips']:.3f} trips / "
            f"{sup['server_work']:.3f} work / {sup['wasted_work']:.3f} wasted"
        )
    print()
    print(report["honest_reading"])


def main(argv: Optional[list[str]] = None) -> int:
    report = run_benchmark()
    out_path = Path(__file__).resolve().parent / "results.json"
    out_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print_table(report)
    print(f"\nwrote {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
