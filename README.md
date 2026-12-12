# Superposition Requests

Quantum-inspired API — a metaphor, not quantum computing. One request
carries multiple possible intents ("branches") in superposition; the server
speculatively evaluates them against current state and a work budget,
prunes the ones that cannot or should not win, **collapses** to the single
best satisfiable branch, executes only that one, and explains the collapse
branch by branch. The client's fallback chain becomes one round trip.

**Live demo:** https://geltraxgt.github.io/superposition-requests/
**Spec:** [SPEC.md](SPEC.md) (RFC-style, explicitly not an IETF document)

![Demo](docs/screenshots/demo.png)
![Collapse animation](docs/screenshots/collapse.gif)

## Why

Fallback chains are everywhere: first class, else business, else economy;
GPU-large, else GPU-small, else CPU; premium model, else standard, else
cached. Written client-side, each fallback is a round trip, and the client
learns about server state one rejection at a time. A superposition request
sends the whole preference structure at once — priorities, amplitudes
(preference weights), declared quality and cost, and the state predicates
each branch requires — and lets the server, which can see the state,
collapse it in one pass.

## How collapse works

- Branches evaluate in deterministic order: priority, then branch_id.
  Evaluating a branch (checking its `requires` predicates against the
  state snapshot) charges 1.0 work unit against the request budget.
- Unsatisfiable branches are pruned with a reason
  (`unsatisfied: seats.first >= 1`, `over_budget`, `budget`).
- Policies decide the winner among satisfiable branches:
  - `priority` — highest-priority satisfiable branch; later branches are
    pruned `lower_priority` without evaluation.
  - `best_fit` — highest declared quality.
  - `weighted` — highest `amplitude² · quality / (1 + cost)`
    (Born-rule flavour: amplitude squared).
  - Under `best_fit`/`weighted`, branch-and-bound prunes `dominated`
    branches for free when they cannot outscore the incumbent.
- Only the collapsed branch executes. The response explains every branch
  (collapsed / pruned / satisfiable_not_chosen, reason, score, eval cost)
  and accounts the work: `spent`, `wasted` (evaluation of branches that
  did not collapse), `evaluated`, `pruned`. Total spent never exceeds the
  budget.
- Deterministic: same request + same state → identical result. No
  randomness, no timestamps in core output.

## Quickstart

```bash
git clone https://github.com/GeltraxGT/superposition-requests.git
cd superposition-requests
./bin/superpose demo     # in-process collapse, branch-by-branch explanation
./bin/superpose bench    # benchmark vs sequential fallback
./bin/superpose serve    # HTTP server on 127.0.0.1:8765
python3 -m unittest discover -s tests -v
```

Library use (Python stdlib only):

```python
from superposition.collapse import collapse
from superposition.model import Request

request = Request.from_dict({
    "request_id": "r1", "policy": "priority", "budget": 20.0,
    "branches": [
        {"branch_id": "first", "operation": "reserve_seat",
         "params": {"class": "first"}, "priority": 1, "amplitude": 0.9,
         "quality": 1.0, "cost": 3.0, "requires": {"seats.first": {">=": 1}}},
        {"branch_id": "economy", "operation": "reserve_seat",
         "params": {"class": "economy"}, "priority": 2, "amplitude": 0.6,
         "quality": 0.55, "cost": 1.0,
         "requires": {"seats.economy": {">=": 1}}}]})
state = {"seats": {"first": 0, "economy": 5}}
print(collapse(request, state)["collapsed_branch_id"])  # economy
```

Over HTTP: `POST /collapse` with the request JSON (optional `"state"`
override) returns the collapse result; `GET /health` returns
`{"status": "ok"}`. A urllib client lives in `superposition/client.py`.

## Benchmark vs sequential fallback

Deterministic simulation (seed 20261212, 2,000 trials/config, real collapse
engine; latency = round_trips × RTT + 1 ms/work-unit). Sequential = client
tries branches in priority order, one round trip per attempt. Full table:
`bench/results.json`, reproduce with `python3 bench/benchmark.py`.

| branches | p(first available) | RTT | seq trips | sup trips | seq ms | sup ms | seq wasted | sup wasted |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 2 | 0.9 | 150 ms | 1.087 | 1.000 | 165.2 | 152.0 | 0.132 | 0.132 |
| 4 | 0.5 | 50 ms | 1.867 | 1.000 | 96.2 | 52.8 | 0.920 | 0.920 |
| 8 | 0.9 | 150 ms | 1.185 | 1.000 | 179.9 | 152.2 | 0.185 | 0.185 |
| 8 | 0.5 | 50 ms | 2.044 | 1.000 | 105.2 | 53.0 | 1.048 | 1.048 |
| 8 | 0.2 | 150 ms | 2.522 | 1.000 | 381.8 | 153.5 | 1.526 | 1.526 |

Honest reading: superposition always costs exactly 1 round trip, and its
latency win grows with RTT and first-choice unavailability (381.8 → 153.5 ms
in the worst row; a small win when the first choice is usually available).
Under the `priority` policy, contract pruning evaluates exactly the
branches a sequential client would attempt, so server work and wasted work
are at **parity** — the speculative-work trade-off appears under
`best_fit`/`weighted`, where a later branch can still outscore the
incumbent: in the policy comparison (8 branches, p=0.5, cheaper fallbacks)
weighted superposition wastes 5.734 work units vs sequential's 1.032, in
exchange for 1 vs 2.027 round trips. When the first choice is usually
available, sequential fallback wastes the least server work. That is the
trade, stated plainly: round trips for speculative evaluation, priced by
the budget.

## Honest limits

- Metaphor, not quantum: ordinary deterministic logic; "amplitude" is a
  preference weight, collapse is argmax under constraints.
- The server pays speculative evaluation work; the budget caps it, and
  `wasted` reports it, but it is real CPU a sequential client might not
  have caused (under best_fit/weighted especially).
- Declared `quality`/`cost`/`amplitude` are client claims; a lying client
  can game scoring within its budget. SPEC.md discusses mitigations;
  none are implemented.
- `requires` predicates let clients probe server state through prune
  reasons — information disclosure to consider before exposing raw state.
- Reference implementation: single server, in-memory state, no auth/TLS,
  Python stdlib only. The web demo is an in-browser simulation of the
  contract rules; no server is contacted.

## Layout

- `superposition/model.py` — branch/request model, validation, predicates
- `superposition/collapse.py` — deterministic collapse engine
- `superposition/server.py` — HTTP server (`POST /collapse`, `GET /health`)
- `superposition/client.py` — urllib client + builders
- `bench/benchmark.py` — benchmark vs sequential fallback
- `web/` — static collapse demo
- `SPEC.md` — RFC-style specification · `CONTRACT.md` — build contract

MIT licensed. Part of the connections slate: new ways of connecting,
each with a spec, a working implementation and an honest benchmark.
