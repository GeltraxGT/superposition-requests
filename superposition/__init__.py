"""Superposition Requests: quantum-inspired collapse API.

One request carries multiple possible intents ("branches") in
superposition; the server evaluates them against state and a work
budget, prunes unsatisfiable / dominated / lower-priority branches,
collapses to the single best satisfiable branch, executes only that
one, and explains the collapse branch by branch.  Metaphor, not
quantum computing.  See CONTRACT.md.
"""

from .collapse import EVAL_COST, collapse, score_branch
from .model import (
    MAX_BRANCHES,
    OPERATORS,
    POLICIES,
    Branch,
    Request,
    evaluate_predicate,
    first_unsatisfied,
    get_path,
)
from .server import DEFAULT_STATE, SuperpositionServer, make_server

__all__ = [
    "Branch",
    "DEFAULT_STATE",
    "EVAL_COST",
    "MAX_BRANCHES",
    "OPERATORS",
    "POLICIES",
    "Request",
    "SuperpositionServer",
    "collapse",
    "evaluate_predicate",
    "first_unsatisfied",
    "get_path",
    "make_server",
    "score_branch",
]
