"""Data model and validation for Superposition Requests.

Wire format and semantics are defined by CONTRACT.md.  This module is
pure stdlib and deterministic: no randomness, no timestamps.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Tuple

POLICIES = ("priority", "best_fit", "weighted")
OPERATORS = (">=", "<=", ">", "<", "==", "!=", "in")
MAX_BRANCHES = 16


def _is_number(value: Any) -> bool:
    # bool is a subclass of int; True/False are never valid numbers here.
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _require_number(name: str, value: Any) -> float:
    if not _is_number(value):
        raise ValueError("%s must be a number, got %r" % (name, value))
    result = float(value)
    # Reject NaN / infinities, which would break deterministic scoring.
    if result != result or result in (float("inf"), float("-inf")):
        raise ValueError("%s must be finite, got %r" % (name, value))
    return result


def _validate_predicate(path: str, predicate: Any) -> None:
    if not isinstance(path, str) or not path:
        raise ValueError("requires path must be a non-empty string, got %r" % (path,))
    if isinstance(predicate, dict):
        if len(predicate) != 1:
            raise ValueError(
                "predicate for %r must have exactly one operator, got %r"
                % (path, predicate)
            )
        op = next(iter(predicate))
        if op not in OPERATORS:
            raise ValueError(
                "unsupported operator %r for %r (allowed: %s)"
                % (op, path, ", ".join(OPERATORS))
            )
        if op == "in" and not isinstance(predicate[op], (list, tuple)):
            raise ValueError("'in' predicate for %r needs a list value" % (path,))


@dataclass
class Branch:
    """One possible intent carried by a request, in superposition."""

    branch_id: str
    operation: str
    params: Dict[str, Any] = field(default_factory=dict)
    priority: int = 1
    amplitude: float = 1.0
    quality: float = 1.0
    cost: float = 0.0
    requires: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.branch_id, str) or not self.branch_id:
            raise ValueError("branch_id must be a non-empty string")
        if not isinstance(self.operation, str) or not self.operation:
            raise ValueError("operation must be a non-empty string")
        if not isinstance(self.params, dict):
            raise ValueError("params must be an object")
        if (
            not isinstance(self.priority, int)
            or isinstance(self.priority, bool)
            or self.priority < 1
        ):
            raise ValueError("priority must be an int >= 1, got %r" % (self.priority,))
        self.amplitude = _require_number("amplitude", self.amplitude)
        if not 0.0 <= self.amplitude <= 1.0:
            raise ValueError("amplitude must be in [0, 1], got %r" % (self.amplitude,))
        self.quality = _require_number("quality", self.quality)
        if not 0.0 <= self.quality <= 1.0:
            raise ValueError("quality must be in [0, 1], got %r" % (self.quality,))
        self.cost = _require_number("cost", self.cost)
        if self.cost < 0.0:
            raise ValueError("cost must be >= 0, got %r" % (self.cost,))
        if not isinstance(self.requires, dict):
            raise ValueError("requires must be an object")
        for path, predicate in self.requires.items():
            _validate_predicate(path, predicate)
        # Defensive copies so later mutation of caller data cannot change
        # a validated branch (determinism).
        self.params = copy.deepcopy(self.params)
        self.requires = copy.deepcopy(self.requires)

    @classmethod
    def from_dict(cls, data: Any) -> "Branch":
        if not isinstance(data, dict):
            raise ValueError("branch must be an object, got %r" % (data,))
        unknown = set(data) - {
            "branch_id", "operation", "params", "priority",
            "amplitude", "quality", "cost", "requires",
        }
        if unknown:
            raise ValueError("unknown branch field(s): %s" % ", ".join(sorted(unknown)))
        if "branch_id" not in data:
            raise ValueError("branch_id is required")
        if "operation" not in data:
            raise ValueError("operation is required")
        return cls(
            branch_id=data["branch_id"],
            operation=data["operation"],
            params=data.get("params", {}),
            priority=data.get("priority", 1),
            amplitude=data.get("amplitude", 1.0),
            quality=data.get("quality", 1.0),
            cost=data.get("cost", 0.0),
            requires=data.get("requires", {}),
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "branch_id": self.branch_id,
            "operation": self.operation,
            "params": copy.deepcopy(self.params),
            "priority": self.priority,
            "amplitude": self.amplitude,
            "quality": self.quality,
            "cost": self.cost,
            "requires": copy.deepcopy(self.requires),
        }


@dataclass
class Request:
    """A superposition request: 1..16 branches, a policy, and a budget."""

    request_id: str
    branches: List[Branch]
    policy: str = "priority"
    budget: float = 20.0

    def __post_init__(self) -> None:
        if not isinstance(self.request_id, str) or not self.request_id:
            raise ValueError("request_id must be a non-empty string")
        if self.policy not in POLICIES:
            raise ValueError(
                "policy must be one of %s, got %r" % (", ".join(POLICIES), self.policy)
            )
        self.budget = _require_number("budget", self.budget)
        if self.budget <= 0.0:
            raise ValueError("budget must be > 0, got %r" % (self.budget,))
        if not isinstance(self.branches, (list, tuple)):
            raise ValueError("branches must be a list")
        self.branches = list(self.branches)
        if not 1 <= len(self.branches) <= MAX_BRANCHES:
            raise ValueError(
                "branches must contain 1..%d entries, got %d"
                % (MAX_BRANCHES, len(self.branches))
            )
        seen = set()
        for branch in self.branches:
            if not isinstance(branch, Branch):
                raise ValueError("each branch must be a Branch, got %r" % (branch,))
            if branch.branch_id in seen:
                raise ValueError("duplicate branch_id %r" % (branch.branch_id,))
            seen.add(branch.branch_id)

    @classmethod
    def from_dict(cls, data: Any) -> "Request":
        if not isinstance(data, dict):
            raise ValueError("request must be an object, got %r" % (data,))
        unknown = set(data) - {"request_id", "policy", "budget", "branches"}
        if unknown:
            raise ValueError("unknown request field(s): %s" % ", ".join(sorted(unknown)))
        if "request_id" not in data:
            raise ValueError("request_id is required")
        if "branches" not in data:
            raise ValueError("branches is required")
        if not isinstance(data["branches"], list):
            raise ValueError("branches must be a list")
        return cls(
            request_id=data["request_id"],
            branches=[Branch.from_dict(b) for b in data["branches"]],
            policy=data.get("policy", "priority"),
            budget=data.get("budget", 20.0),
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "request_id": self.request_id,
            "policy": self.policy,
            "budget": self.budget,
            "branches": [b.to_dict() for b in self.branches],
        }


def get_path(state: Mapping[str, Any], path: str) -> Tuple[bool, Any]:
    """Look up a dotted path in nested dicts. Returns (found, value)."""
    current: Any = state
    for part in path.split("."):
        if not isinstance(current, dict) or part not in current:
            return (False, None)
        current = current[part]
    return (True, current)


def _apply_operator(op: str, actual: Any, expected: Any) -> bool:
    try:
        if op == ">=":
            return bool(actual >= expected)
        if op == "<=":
            return bool(actual <= expected)
        if op == ">":
            return bool(actual > expected)
        if op == "<":
            return bool(actual < expected)
        if op == "==":
            return bool(actual == expected)
        if op == "!=":
            return bool(actual != expected)
        if op == "in":
            return actual in expected
    except TypeError:
        # Incomparable types (e.g. str >= int) mean unsatisfied, not a crash.
        return False
    raise ValueError("unsupported operator %r" % (op,))  # pragma: no cover


def evaluate_predicate(state: Mapping[str, Any], path: str, predicate: Any) -> bool:
    """True iff the predicate holds. A missing path is unsatisfied."""
    found, actual = get_path(state, path)
    if not found:
        return False
    if isinstance(predicate, dict):
        op, expected = next(iter(predicate.items()))
        return _apply_operator(op, actual, expected)
    return bool(actual == predicate)


def describe_predicate(path: str, predicate: Any) -> str:
    """Human-readable predicate, e.g. ``seats.first >= 1``."""
    if isinstance(predicate, dict):
        op, expected = next(iter(predicate.items()))
        return "%s %s %r" % (path, op, expected) if isinstance(expected, str) else (
            "%s %s %s" % (path, op, expected)
        )
    return "%s == %r" % (path, predicate) if isinstance(predicate, str) else (
        "%s == %s" % (path, predicate)
    )


def first_unsatisfied(
    branch: Branch, state: Mapping[str, Any]
) -> Optional[str]:
    """Reason string for the first failing requirement, or None.

    Requirements are checked in sorted path order so the reported reason
    is deterministic regardless of JSON key order.
    """
    for path in sorted(branch.requires):
        predicate = branch.requires[path]
        if not evaluate_predicate(state, path, predicate):
            return "unsatisfied: %s" % describe_predicate(path, predicate)
    return None
