# Superposition Requests

```
Network Working Group                                          Experimental
Request for Comments: XXXX (unassigned)
Category: Experimental
```

> **Status of this memo.** This document is written in the style of an
> RFC for readability. It is **not an IETF document**, has not been
> reviewed by the IETF, and has no RFC number. It specifies an
> experimental, single-server reference protocol implemented in this
> repository. Distribution of this memo is unlimited (MIT licence, see
> `LICENSE`).

## Abstract

A Superposition Request carries several possible intents — *branches* —
in a single request. Instead of the client trying its first choice,
waiting for a rejection, then trying its second choice (the sequential
fallback chain), the server speculatively evaluates the branches
against a snapshot of its state and a client-declared work budget,
prunes branches that are unsatisfiable, dominated, or lower-priority
than an already-satisfiable branch, *collapses* to the single best
satisfiable branch under a declared policy, executes only that branch,
and returns a branch-by-branch explanation of the collapse. The
fallback chain becomes one round trip, at the price of speculative
evaluation work on the server.

The name is a metaphor borrowed from quantum mechanics. Nothing in
this protocol is quantum; see Section 11, "Honest Limits".

## 1. Introduction

Many API interactions are really ordered preferences: "a first-class
seat, failing that business, failing that economy"; "a large GPU
instance, failing that a small one, failing that CPU". Today the
client encodes that preference as a retry loop: one round trip per
rejected alternative, with latency multiplying under contention —
exactly when alternatives are most likely to be needed.

Superposition Requests move the preference list into one request. The
client declares, for each branch, what it wants (`operation`,
`params`), how much it wants it (`priority`, `amplitude`, `quality`),
what it expects execution to cost (`cost`), and the state conditions
under which the branch is acceptable (`requires`). The server decides,
deterministically, which single branch — if any — executes, and says
why every other branch did not.

Design goals:

- **One round trip** for an ordered-preference interaction.
- **Determinism**: the same request against the same state always
  produces the identical result (Section 8).
- **Bounded server work**: a client-declared `budget` caps total work,
  speculative evaluation included (Section 7).
- **Explainability**: every branch gets a verdict and a reason.
- **Execute at most one branch.** Evaluation is speculative;
  execution is singular.

Non-goals: distributed consensus, multi-server state, authentication,
transport security, and any form of quantum computation.

## 2. Terminology

The key words "MUST", "MUST NOT", "SHOULD", and "MAY" in this document
are to be interpreted as described in RFC 2119. (Citing RFC 2119 does
not make this document an IETF publication.)

- **Branch** — one candidate intent within a request: an operation
  with parameters, preference metadata, and state requirements.
- **Superposition** — the set of branches in a request before the
  server has decided between them. A metaphor; see Section 11.
- **Evaluation** — checking a branch's `requires` predicates against
  the state snapshot. Evaluation charges work (Section 7) and has no
  side effects.
- **Satisfiable** — a branch whose every `requires` predicate holds
  against the state snapshot and whose declared `cost` fits the
  remaining budget.
- **Pruning** — eliminating a branch without executing it, with a
  recorded reason. Some pruning happens without evaluation.
- **Collapse** — selecting the single winning satisfiable branch
  under the request's policy and executing it.
- **No collapse** — the outcome when no branch is satisfiable within
  budget; nothing executes.
- **Incumbent** — the best satisfiable branch found so far during
  evaluation, used for branch-and-bound pruning.
- **Work unit** — the abstract accounting unit for server effort:
  1.0 per branch evaluation, plus the declared `cost` of the
  collapsed branch.
- **State snapshot** — the server-side state object against which
  `requires` predicates are checked for one request.

## 3. Superposition Format

Requests and responses are JSON objects. Field names are exact;
unknown fields SHOULD be ignored by receivers for forward
compatibility, but the reference implementation may reject malformed
known fields (Section 9.3).

### 3.1 Request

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

| Field        | Type   | Constraints                                   |
|--------------|--------|-----------------------------------------------|
| `request_id` | string | Client-chosen identifier, echoed back.        |
| `policy`     | string | `"priority"`, `"best_fit"`, or `"weighted"`.  |
| `budget`     | number | `> 0`. Max total server work units (Section 7). |
| `branches`   | array  | 1 to 16 branch objects (Section 3.2).         |

### 3.2 Branch

| Field       | Type   | Constraints                                             |
|-------------|--------|---------------------------------------------------------|
| `branch_id` | string | Unique within the request.                              |
| `operation` | string | Name of the operation to execute if collapsed.          |
| `params`    | object | Parameters for the operation. Opaque to the protocol.   |
| `priority`  | int    | `>= 1`; 1 is most preferred. Need not be unique.        |
| `amplitude` | number | In `[0, 1]`. Preference weight; the `weighted` policy uses `amplitude^2` (Born-rule flavour, metaphor only). |
| `quality`   | number | In `[0, 1]`. Declared utility if this branch collapses. |
| `cost`      | number | `>= 0`. Declared execution work units if collapsed.     |
| `requires`  | object | Map of dotted state path to predicate (Section 4). May be empty, meaning unconditionally satisfiable (budget permitting). |

`quality`, `cost`, and `amplitude` are **declared by the client** and
are not verified by the server. Section 10.3 discusses the
consequences.

### 3.3 Response (collapse result)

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

| Field                 | Type          | Meaning                                             |
|-----------------------|---------------|-----------------------------------------------------|
| `request_id`          | string        | Echoed from the request.                            |
| `status`              | string        | `"collapsed"` or `"no_collapse"`.                   |
| `policy`              | string        | Echoed from the request.                            |
| `collapsed_branch_id` | string / null | The executed branch, or null on `no_collapse`.      |
| `result`              | object / null | Handler result for the collapsed branch, or null.   |
| `explanation`         | array         | One entry per branch (Section 3.4).                 |
| `work`                | object        | Work accounting (Section 7).                        |

### 3.4 Explanation entry

| Field       | Type          | Meaning                                                       |
|-------------|---------------|---------------------------------------------------------------|
| `branch_id` | string        | The branch this entry describes.                              |
| `verdict`   | string        | `"collapsed"`, `"pruned"`, or `"satisfiable_not_chosen"`.     |
| `reason`    | string        | Human-readable reason (vocabulary in Section 6.4).            |
| `score`     | number / null | The branch's policy score if it was satisfiable; null if pruned. |
| `eval_cost` | number        | Work charged for evaluating this branch: 1.0 if evaluated, 0 if pruned without evaluation. |

Every branch in the request MUST appear exactly once in
`explanation`. At most one entry has verdict `"collapsed"`, and
exactly one does iff `status` is `"collapsed"`.

## 4. Predicate Language

`requires` maps a **dotted state path** (e.g. `"seats.first"`,
`"gpu.large.available"`) to a **predicate**. The path is resolved by
walking nested objects in the state snapshot. A missing path makes
the predicate **unsatisfied** — it is never an error.

A predicate is either:

- a **scalar** (string, number, boolean, null): equality against the
  state value; or
- a **single-key object** `{op: value}` where `op` is one of
  `">="`, `"<="`, `">"`, `"<"`, `"=="`, `"!="`, `"in"`.

Semantics:

- Comparison operators compare the state value against `value` in the
  natural ordering for numbers and strings. Comparing incompatible
  types is unsatisfied, not an error.
- `"in"` holds iff the state value is a member of `value`, which
  MUST be an array.
- `"=="` and scalar predicates are deep equality for JSON values.
- A branch is predicate-satisfied iff **every** entry in `requires`
  holds (logical AND). An empty `requires` is trivially satisfied.
  There is no OR, negation of compound expressions, or arithmetic in
  the predicate language; clients express alternatives as separate
  branches, which is the point of the protocol.

Example: `{"seats.first": {">=": 1}, "cabin.open": true}` requires at
least one first-class seat and an open cabin.

## 5. Policies and Scoring

Each satisfiable branch receives a **score** under the request's
policy. The winner is the highest score; ties are broken by lower
`priority`, then by `branch_id` ascending (lexicographic).

| Policy      | Score                          | Meaning                                   |
|-------------|--------------------------------|-------------------------------------------|
| `priority`  | `-priority`                    | Strict preference order. Always collapses the highest-priority satisfiable branch. |
| `best_fit`  | `quality`                      | Highest declared utility, regardless of priority order. |
| `weighted`  | `amplitude^2 * quality / (1 + cost)` | Preference weight (squared, Born-rule flavour) times utility, discounted by declared cost. |

Scores are computed entirely from declared branch fields. They are
therefore known **before** evaluation; evaluation only decides
satisfiability. This is what makes exact branch-and-bound pruning
possible (Section 6.3).

## 6. Collapse Rules

Collapse is a deterministic procedure over the request and a state
snapshot.

### 6.1 Evaluation order

Branches are considered in order of `priority` ascending, then
`branch_id` ascending — regardless of their order in the request's
`branches` array. Shuffling the array MUST NOT change the outcome.

### 6.2 Evaluation and satisfiability

Considering a branch, in order:

1. **Prune-without-evaluation checks** (Section 6.3) run first. A
   branch pruned here charges `eval_cost` 0.
2. **Budget check**: if evaluating this branch would exceed the
   budget (`spent_so_far + 1.0 > budget`), this branch and every
   remaining branch are pruned with reason `"budget"` and
   `eval_cost` 0. Evaluation stops.
3. **Evaluate**: charge 1.0 work unit (`eval_cost` 1.0) and check
   every `requires` predicate against the state snapshot.
   - If any predicate fails, the branch is pruned with reason
     `"unsatisfied: <path> <op> <value>"` naming a failing predicate
     (for a scalar predicate, `<op>` is `==`).
   - Else, if `spent_so_far + cost > budget` (with `spent_so_far`
     including this branch's evaluation charge), the branch is pruned
     with reason `"over_budget"`: it is satisfiable in principle but
     executing it would break the budget.
   - Else the branch is **satisfiable**, receives its policy score,
     and becomes the incumbent if it beats the current incumbent
     under the winner rule (Section 5).

### 6.3 Pruning without evaluation

- **`priority` policy — `lower_priority`**: once a satisfiable branch
  has been found, every later (lower-priority) branch is pruned with
  reason `"lower_priority"` and `eval_cost` 0. Under strict priority
  no later branch can win, so evaluating it would be pure waste.
- **`best_fit` / `weighted` policies — `dominated`**: if a branch's
  maximum possible score cannot beat the incumbent satisfiable
  branch's score, it is pruned with reason `"dominated"` and
  `eval_cost` 0, without evaluating its predicates. Because scores
  are declared, the maximum possible score is exact (`quality` for
  `best_fit`; `amplitude^2 * quality / (1 + cost)` for `weighted`),
  so this bound never prunes a branch that could have won. Given the
  evaluation order (Section 6.1), a later branch whose score merely
  equals the incumbent's also cannot win the tie-break, and is
  dominated.

### 6.4 Verdicts and reasons

After all branches are considered:

- If at least one branch is satisfiable, the winner (Section 5)
  collapses: verdict `"collapsed"`, with a reason naming the policy
  rule it won by (e.g. `"highest-priority satisfiable branch"` under
  `priority`). Only the collapsed branch executes (Section 6.5).
  Other satisfiable branches get verdict
  `"satisfiable_not_chosen"`.
- If no branch is satisfiable, `status` is `"no_collapse"`,
  `collapsed_branch_id` and `result` are null, and nothing executes.
- Pruned branches have verdict `"pruned"` and one of the reasons
  `"unsatisfied: <path> <op> <value>"`, `"over_budget"`, `"budget"`,
  `"lower_priority"`, or `"dominated"`.

### 6.5 Execution

Only the collapsed branch executes, via a server-side handler
registry mapping `operation` to a callable
`(params, state) -> JSON-able result`. If no handler is registered
for the operation, the result is the simulated echo
`{"operation": ..., "params": ..., "simulated": true}`. Handlers for
pruned or non-chosen branches MUST NOT be invoked; evaluation MUST
NOT have side effects.

## 7. Work Accounting

Work is accounted in abstract units, declared up front so the client
can bound what it is asking the server to spend:

- Evaluating a branch charges **1.0** unit.
- Executing the collapsed branch charges its declared **`cost`**.
- Pruning without evaluation charges **0**.

The response's `work` object reports:

| Field       | Meaning                                                              |
|-------------|----------------------------------------------------------------------|
| `spent`     | Total work charged: all evaluation charges plus the collapsed branch's `cost` (0 execution charge on `no_collapse`). |
| `wasted`    | Evaluation work spent on branches that did not collapse. The collapsed branch's execution cost is spent, never wasted; its evaluation charge is not wasted either. |
| `evaluated` | Number of branches actually evaluated (`eval_cost` 1.0).             |
| `pruned`    | Number of branches with verdict `"pruned"`.                          |

Invariants: `spent <= budget` always; `wasted <= spent`; on
`no_collapse`, `wasted == spent` (all evaluation was speculative and
nothing executed). The budget check in Section 6.2 guarantees the
first invariant: evaluation stops before the budget is exceeded, and
a branch whose execution would exceed the budget is pruned
`over_budget` rather than collapsed.

Note what work accounting is **not**: it is not a measurement of CPU
time. Evaluation is charged a flat 1.0 regardless of predicate count,
and execution is charged the client-declared `cost`, which the server
does not verify. It is a cooperative budgeting mechanism, not a
billing meter (see Section 10.2).

## 8. Determinism Guarantees

For a fixed request and a fixed state snapshot, collapse MUST produce
an identical result object, every time:

- Evaluation order is fully determined by (`priority`, `branch_id`).
- Scores, pruning, and tie-breaking are pure functions of declared
  fields and predicate outcomes.
- No randomness is used anywhere in collapse. The `weighted` policy's
  `amplitude^2` is a deterministic weight, not a probability sample.
- No timestamps, server identifiers, or other ambient data appear in
  the core result.

Consequences clients may rely on: retrying an identical request
against unchanged state is idempotent in outcome (though a handler
with side effects will run again if the branch collapses again —
idempotency of execution is the handler's responsibility), and
reordering the `branches` array does not change the winner.

## 9. HTTP Binding

The reference server is a single-process, standard-library HTTP
server. The binding is deliberately minimal:

### 9.1 `POST /collapse`

Request body: a superposition request (Section 3.1), optionally with
an additional `"state"` object that overrides the server's default
state snapshot for this request (a reference-implementation
convenience for demos and tests; production deployments would not
accept client-supplied state — see Section 10.4).

Response: `200` with the collapse result (Section 3.3) for both
`collapsed` and `no_collapse` outcomes — `no_collapse` is a normal
answer, not an error.

### 9.2 `GET /health`

Response: `200 {"status": "ok"}`.

### 9.3 Errors

An invalid request (malformed JSON, missing or mistyped fields,
branch count outside 1..16, duplicate `branch_id`, `priority < 1`,
`amplitude` or `quality` outside `[0, 1]`, `cost < 0`,
`budget <= 0`, unknown `policy`, malformed predicate) yields
`400 {"error": "<message>"}`. Validation happens before any
evaluation, so an invalid request charges no work and executes
nothing.

### 9.4 Transport notes

The reference server provides no authentication and no TLS, and holds
state in memory in one process. It is a reference implementation for
experimenting with the semantics, not a production service.

## 10. Security Considerations

### 10.1 Branch flooding

Each branch can force speculative evaluation work, so an unbounded
branch list is a work-amplification vector: one small request, much
server effort. Mitigations in this specification: the hard cap of 16
branches per request, the flat 1.0 evaluation charge counted against
a mandatory budget, and prune-without-evaluation rules that skip
branches which cannot win. Deployments SHOULD additionally rate-limit
requests per client and cap request body size; neither is in the
reference server.

### 10.2 Budget abuse

The `budget` is declared by the client, so a client can simply
declare an enormous budget and ask for maximal speculative work on
every request. The budget bounds work **per request relative to what
the client asked for**; it does not protect the server from the
client. A real deployment MUST impose its own server-side ceiling on
budget (and on branch count) regardless of the declared value, and
treat the declared budget as a request, not an entitlement. Likewise,
because evaluation is charged a flat 1.0, a branch with many
predicates over a deep state tree costs the server more than the
accounting admits; predicate count and path depth SHOULD be capped
server-side.

### 10.3 Declared quality/cost lying

`quality`, `cost`, and `amplitude` are client-declared and
unverified. A client can inflate `quality` or `amplitude` to win
`best_fit`/`weighted` collapses against other clients' branches, or
understate `cost` so a branch fits a budget it should not — the
server then does more execution work than was accounted. Within a
single client's own request, lying only distorts the client's own
preferences. Across clients competing for shared resources (the seat
example), declared fields MUST NOT be trusted for fairness or
billing: servers SHOULD derive cost from the operation itself, cap or
ignore declared quality for cross-client decisions, and treat
amplitude as a hint. The reference implementation trusts declared
fields, which is acceptable only because it is single-tenant and
simulated.

### 10.4 State probing via `requires`

`requires` predicates plus the explanation channel form an oracle over
server state: a client can submit branches probing
`{"seats.first": {">=": 5}}`, `{">=": 6}`, … and read exactly which
predicates were unsatisfied, reconstructing state values it may have
no right to see — including state unrelated to any operation it could
legitimately perform. The `unsatisfied: <path> <op> <value>` reason
confirms the probe was evaluated. Mitigations: restrict predicate
paths to an allow-list relevant to the operation, avoid returning
fine-grained reasons to untrusted clients, rate-limit probing
patterns, and never accept client-supplied `state` outside demos
(Section 9.1). The reference implementation does none of this; it
assumes a trusted, local client.

### 10.5 Execution safety

Only the collapsed branch executes, and evaluation is side-effect
free, so speculative branches cannot trigger operations the client
did not ultimately get. Handlers MUST still authorise the collapsed
operation as they would a direct request: superposition is a
selection mechanism, not an authorisation bypass. A branch that
collapses is exactly as privileged as the same operation sent alone —
no more, and the server MUST ensure no less checking happens because
the operation arrived inside a superposition.

## 11. Honest Limits

- **Metaphor, not quantum.** "Superposition", "amplitude", "collapse",
  and the Born-rule flavour of `amplitude^2` are borrowed vocabulary.
  There is no quantum state, no interference, no entanglement, and no
  quantum speedup. The server evaluates ordinary predicates over
  ordinary JSON, sequentially and deterministically. The metaphor is
  useful because "many intents, one outcome, explained" is genuinely
  the shape of the API — nothing deeper is claimed.
- **Speculative work costs real resources.** The round trips saved
  are paid for with server-side evaluation of branches that mostly do
  not execute; `work.wasted` is that cost made visible. Under
  `best_fit`/`weighted`, every non-dominated branch is evaluated even
  though at most one executes. If evaluation is expensive or
  alternatives are rarely needed, sequential fallback can be cheaper
  overall. This protocol trades server work for client latency; it is
  not a free optimisation.
- **Declared fields can be lied about** (Section 10.3), and the work
  accounting is cooperative, not measured (Section 7).
- **Single-server reference.** State is one in-memory snapshot in one
  process; there is no replication, consensus, persistence,
  authentication, or TLS. Predicate evaluation against a snapshot
  also means the state can change between evaluation and execution in
  a real system; the reference implementation does not address that
  race, and handlers must tolerate it.
- **Bounded expressiveness.** Predicates are AND-only comparisons
  over dotted paths (Section 4). Anything richer belongs in separate
  branches or in the handler.
- **The demo is a simulation.** The static page under `web/`
  re-implements these rules in the browser to visualise collapse; it
  talks to no server and its counters are computed from the same
  contract rules, labelled as simulation.

## 12. References

- RFC 2119, "Key words for use in RFCs to Indicate Requirement
  Levels" — cited for terminology only.
- `CONTRACT.md` in this repository — the binding build contract this
  specification was written to match.
- `README.md` in this repository — project overview and benchmark
  results (when present).
