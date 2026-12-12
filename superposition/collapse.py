"""Deterministic collapse engine (CONTRACT.md, slice A).

Evaluation order is priority ascending, then branch_id ascending.
Evaluating a branch charges 1.0 work unit.  Only the collapsed branch
executes, through a handler registry; with no handler the result is a
simulated echo.  Same request + same state -> identical result dict.
"""

from __future__ import annotations

import copy
from typing import Any, Callable, Dict, Mapping, Optional, Union

from .model import Branch, Request, first_unsatisfied

EVAL_COST = 1.0

Handler = Callable[[Dict[str, Any], Dict[str, Any]], Any]

_COLLAPSED_REASONS = {
    "priority": "highest-priority satisfiable branch",
    "best_fit": "highest-quality satisfiable branch",
    "weighted": "highest weighted-score satisfiable branch",
}


def score_branch(branch: Branch, policy: str) -> float:
    """Declared score of a branch under a policy (known pre-evaluation)."""
    if policy == "priority":
        return float(-branch.priority)
    if policy == "best_fit":
        return float(branch.quality)
    if policy == "weighted":
        # Born-rule flavour: amplitude squared, discounted by cost.
        return (branch.amplitude ** 2) * branch.quality / (1.0 + branch.cost)
    raise ValueError("unknown policy %r" % (policy,))


def _beats(candidate: Branch, candidate_score: float,
           incumbent: Branch, incumbent_score: float) -> bool:
    """Winner order: highest score, then lower priority, then branch_id."""
    if candidate_score != incumbent_score:
        return candidate_score > incumbent_score
    if candidate.priority != incumbent.priority:
        return candidate.priority < incumbent.priority
    return candidate.branch_id < incumbent.branch_id


def collapse(
    request: Union[Request, Mapping[str, Any]],
    state: Optional[Mapping[str, Any]] = None,
    handlers: Optional[Mapping[str, Handler]] = None,
) -> Dict[str, Any]:
    """Collapse a superposition request against a state snapshot.

    ``state`` is passed to the executing handler as a plain dict (the
    handler may mutate it; callers that need isolation pass a copy).
    ``handlers`` maps operation -> callable(params, state) -> result.
    """
    if not isinstance(request, Request):
        request = Request.from_dict(dict(request))
    if state is None:
        state = {}
    if not isinstance(state, Mapping):
        raise ValueError("state must be an object")
    handlers = handlers or {}

    ordered = sorted(request.branches, key=lambda b: (b.priority, b.branch_id))
    explanations: Dict[str, Dict[str, Any]] = {}
    spent = 0.0
    evaluated = 0
    incumbent: Optional[Branch] = None
    incumbent_score: Optional[float] = None

    def record(branch: Branch, verdict: str, reason: str,
               score: Optional[float], eval_cost: float) -> None:
        explanations[branch.branch_id] = {
            "branch_id": branch.branch_id,
            "verdict": verdict,
            "reason": reason,
            "score": score,
            "eval_cost": eval_cost,
        }

    for branch in ordered:
        # Pruning without evaluation (eval_cost 0).
        if incumbent is not None and request.policy == "priority":
            record(branch, "pruned", "lower_priority", None, 0.0)
            continue
        if incumbent is not None and request.policy in ("best_fit", "weighted"):
            # Branch-and-bound: scores are declared, so the bound is exact.
            # A later branch also loses every tie (evaluation order is the
            # tie-break order), so "<=" incumbent score cannot win.
            if score_branch(branch, request.policy) <= incumbent_score:
                record(branch, "pruned", "dominated", None, 0.0)
                continue
        # Budget gate for the next evaluation.  Once an incumbent exists
        # its execution cost is reserved, so total spent (evaluation +
        # execution) can never exceed the budget.
        reserve = incumbent.cost if incumbent is not None else 0.0
        if spent + EVAL_COST + reserve > request.budget:
            record(branch, "pruned", "budget", None, 0.0)
            continue

        spent += EVAL_COST
        evaluated += 1
        unsatisfied = first_unsatisfied(branch, state)
        if unsatisfied is not None:
            record(branch, "pruned", unsatisfied, None, EVAL_COST)
            continue
        if spent + branch.cost > request.budget:
            record(branch, "pruned", "over_budget", None, EVAL_COST)
            continue

        score = score_branch(branch, request.policy)
        if incumbent is None or _beats(branch, score, incumbent, incumbent_score):
            if incumbent is not None:
                record(
                    incumbent, "satisfiable_not_chosen",
                    "satisfiable but outscored by collapsed branch",
                    incumbent_score, EVAL_COST,
                )
            incumbent = branch
            incumbent_score = score
            record(branch, "collapsed", _COLLAPSED_REASONS[request.policy],
                   score, EVAL_COST)
        else:
            record(
                branch, "satisfiable_not_chosen",
                "satisfiable but outscored by collapsed branch",
                score, EVAL_COST,
            )

    result = None
    if incumbent is not None:
        spent += incumbent.cost
        handler = handlers.get(incumbent.operation)
        if handler is None:
            result = {
                "operation": incumbent.operation,
                "params": copy.deepcopy(incumbent.params),
                "simulated": True,
            }
        else:
            # Only the collapsed branch ever reaches a handler.
            result = handler(copy.deepcopy(incumbent.params), state)  # type: ignore[arg-type]

    pruned = sum(1 for e in explanations.values() if e["verdict"] == "pruned")
    wasted = evaluated * EVAL_COST - (EVAL_COST if incumbent is not None else 0.0)
    return {
        "request_id": request.request_id,
        "status": "collapsed" if incumbent is not None else "no_collapse",
        "policy": request.policy,
        "collapsed_branch_id": incumbent.branch_id if incumbent else None,
        "result": result,
        "explanation": [explanations[b.branch_id] for b in ordered],
        "work": {
            "spent": spent,
            "wasted": wasted,
            "evaluated": evaluated,
            "pruned": pruned,
        },
    }
