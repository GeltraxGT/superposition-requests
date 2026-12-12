# Superposition Requests — binding build contract

Quantum-inspired API (metaphor, not quantum computing). One request carries
multiple possible intents ("branches") in superposition. The server
speculatively evaluates branches against current state and a work budget,
prunes unsatisfiable / dominated / lower-priority branches, collapses to the
single best satisfiable branch, executes only that one, and explains the
collapse branch by branch. The client fallback chain becomes one round trip.

## Wire format (JSON)

Request:
```json
{"request_id": "r1", "policy": "priority", "budget": 20.0,
 "branches": [
   {"branch_id": "first", "operation": "reserve_seat",
    "params": {"class": "first"}, "priority": 1, "amplitude": 0.9,
    "quality": 1.0, "cost": 3.0,
    "requires": {"seats.first": {">=": 1}}},
   {"branch_id": "economy", "operation": "reserve_seat",
    "params": {"class": "economy"}, "priority": 2, "amplitude": 0.6,
    "quality": 0.55, "cost": 1.0,
    "requires": {"seats.economy": {">=": 1}}}]}
```

Branch fields:
- branch_id: str, unique within request. operation: str. params: object.
- priority: int >= 1 (1 = most preferred). amplitude: float in [0,1]
  (preference weight; weighted policy uses amplitude^2, Born-rule flavour).
- quality: float in [0,1] (declared utility if this branch collapses).
- cost: float >= 0 (declared execution work units if collapsed).
- requires: object mapping dotted state path -> predicate. Predicate is
  either a scalar (equality) or {op: value} with op in
  ">=", "<=", ">", "<", "==", "!=", "in". Missing path = unsatisfied.
- 1..16 branches per request. budget: float > 0 (max total server work
  units: speculative evaluation + execution). policy: "priority" |
  "best_fit" | "weighted".

Response (collapse result):
```json
{"request_id": "r1", "status": "collapsed", "policy": "priority",
 "collapsed_branch_id": "economy",
 "result": {"operation": "reserve_seat", "params": {"class": "economy"},
            "simulated": true},
 "explanation": [
   {"branch_id": "first", "verdict": "pruned",
    "reason": "unsatisfied: seats.first >= 1", "score": null,
    "eval_cost": 1.0},
   {"branch_id": "economy", "verdict": "collapsed",
    "reason": "highest-priority satisfiable branch", "score": -2.0,
    "eval_cost": 1.0}],
 "work": {"spent": 3.0, "wasted": 1.0, "evaluated": 2, "pruned": 1}}
```
- status: "collapsed" | "no_collapse" (collapsed_branch_id/result null).
- verdict: "collapsed" | "pruned" | "satisfiable_not_chosen".
- work.wasted = evaluation work spent on branches that did not collapse.
  Execution cost of the collapsed branch is spent, never wasted.

## Collapse semantics (core, slice A) — deterministic

- Evaluation order: priority ascending, then branch_id ascending.
- Evaluating a branch (checking requires) charges 1.0 work unit. If the
  next evaluation would exceed budget, all remaining branches are pruned
  with reason "budget" (eval_cost 0).
- A branch is satisfiable iff every requires predicate holds against the
  state snapshot AND spent_so_far + branch.cost <= budget; otherwise pruned
  ("unsatisfied: <path> <op> <value>" / "over_budget").
- Scores: priority policy score = -priority; best_fit score = quality;
  weighted score = amplitude^2 * quality / (1 + cost).
  Winner = highest score; ties broken by lower priority, then branch_id.
  Priority policy therefore always collapses the highest-priority
  satisfiable branch (priority respect is a tested invariant).
- Pruning without evaluation (eval_cost 0):
  - priority policy: once a satisfiable branch is found, every later
    (lower-priority) branch is pruned "lower_priority".
  - best_fit/weighted: branch-and-bound — if a branch's maximum possible
    score (quality, resp. amplitude^2*quality/(1+cost) — both known before
    evaluation) cannot beat the incumbent satisfiable score, prune
    "dominated" without evaluating. (Scores are declared, so the bound is
    exact; evaluation only decides satisfiability.)
- Only the collapsed branch executes, via a handler registry
  operation -> callable(params, state) -> JSON-able result. No handler:
  result = {"operation":..., "params":..., "simulated": true}.
- Determinism: same request + same state -> identical result dict.
  No randomness, no timestamps in core output.

## HTTP (slice A server)
- POST /collapse {request..., "state": {...} optional override} -> 200
  collapse result (both statuses); invalid request -> 400 {"error": str}.
- GET /health -> 200 {"status": "ok"}.
- ThreadingHTTPServer, stdlib only; server holds a default state dict and
  handler registry; start()/stop() for tests; ephemeral port support.

## Slices
- A (core): superposition/__init__.py, superposition/model.py (dataclasses,
  validation, from_dict/to_dict), superposition/collapse.py (engine),
  superposition/server.py, tests/test_core.py, tests/test_server.py.
  Tests must cover: collapse determinism (same input -> identical output,
  branch order shuffled in request -> same winner), priority respect,
  pruning reasons (unsatisfied/over_budget/budget/lower_priority/dominated),
  no_collapse, work accounting (spent/wasted), validation errors,
  only-collapsed-executes (handler call counts), HTTP round trip + 400.
- B (client+bench+CLI): superposition/client.py (urllib client:
  collapse(base_url, request, state=None), Branch/Request builder helpers),
  bench/benchmark.py (deterministic simulation vs sequential fallback:
  branch counts 2/4/8, first-choice availability sweeps, simulated RTT
  5/50/150 ms; metrics round_trips, latency_ms, server work, wasted work;
  writes bench/results.json + prints table; use the real collapse engine
  when importable, else a contract-faithful simulator — integration pins
  it to the real engine), bin/superpose (demo|bench|serve, exit 0/2/1),
  tests/test_client.py, tests/test_bench.py.
- C (spec+demo): SPEC.md (RFC-style: abstract, terminology, superposition
  format, collapse rules, determinism, work accounting, security
  considerations — branch flooding / budget abuse / declared-quality lying,
  honest limits: metaphor not quantum, speculative work cost),
  web/index.html + web/superposition.js + web/superposition.css (static
  demo: request splitting into branch paths, pruned branches fading,
  collapse to one; policy + availability + budget controls; counters vs
  sequential fallback; loading state first, no external resources,
  accessible, reduced-motion), index.html root redirect to web/,
  tests/test_web_contract.py.

## Rules
Python stdlib only. unittest, Python 3.10+3.12 CI. MIT. Honest limits:
metaphor not quantum; server pays speculative evaluation work; declared
quality/cost can be lied about; single server, no auth/TLS.
No backdating, no farming. Real PRs/issues only.
