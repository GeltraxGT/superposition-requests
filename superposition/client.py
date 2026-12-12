"""Client for Superposition Requests (slice B).

Stdlib-only urllib client plus Branch/Request builder helpers that validate
against CONTRACT.md before anything goes over the wire.

Usage:
    from superposition.client import Branch, Request, collapse

    request = Request(
        request_id="r1",
        branches=[
            Branch("first", "reserve_seat", {"class": "first"}, priority=1,
                   amplitude=0.9, quality=1.0, cost=3.0,
                   requires={"seats.first": {">=": 1}}),
            Branch("economy", "reserve_seat", {"class": "economy"}, priority=2,
                   amplitude=0.6, quality=0.55, cost=1.0,
                   requires={"seats.economy": {">=": 1}}),
        ],
        policy="priority",
        budget=20.0,
    )
    result = collapse("http://127.0.0.1:8765", request)

``collapse`` also accepts a plain request dict (validated locally, sent
as-is) and an optional ``state`` override dict, per the contract's
POST /collapse wire format.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Optional, Sequence, Union

POLICIES = ("priority", "best_fit", "weighted")
MAX_BRANCHES = 16
PREDICATE_OPS = (">=", "<=", ">", "<", "==", "!=", "in")

__all__ = [
    "Branch",
    "Request",
    "make_branch",
    "make_request",
    "collapse",
    "ClientError",
    "HttpError",
    "POLICIES",
    "MAX_BRANCHES",
]


class ClientError(Exception):
    """Transport-level failure: unreachable server, bad response, timeout."""


class HttpError(ClientError):
    """The server answered with a non-2xx status (e.g. 400 invalid request)."""

    def __init__(self, status: int, message: str, body: str = "") -> None:
        self.status = status
        self.body = body
        super().__init__(f"HTTP {status}: {message}")


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _validate_branch_fields(
    branch_id: Any,
    operation: Any,
    params: Any,
    priority: Any,
    amplitude: Any,
    quality: Any,
    cost: Any,
    requires: Any,
) -> None:
    if not isinstance(branch_id, str) or not branch_id:
        raise ValueError("branch_id must be a non-empty string")
    if not isinstance(operation, str) or not operation:
        raise ValueError(f"branch {branch_id!r}: operation must be a non-empty string")
    if not isinstance(params, Mapping):
        raise ValueError(f"branch {branch_id!r}: params must be an object")
    if not isinstance(priority, int) or isinstance(priority, bool) or priority < 1:
        raise ValueError(f"branch {branch_id!r}: priority must be an int >= 1")
    for name, value in (("amplitude", amplitude), ("quality", quality)):
        if not _is_number(value) or not 0.0 <= float(value) <= 1.0:
            raise ValueError(f"branch {branch_id!r}: {name} must be a number in [0, 1]")
    if not _is_number(cost) or float(cost) < 0.0:
        raise ValueError(f"branch {branch_id!r}: cost must be a number >= 0")
    if not isinstance(requires, Mapping):
        raise ValueError(f"branch {branch_id!r}: requires must be an object")
    for path, predicate in requires.items():
        if not isinstance(path, str) or not path:
            raise ValueError(f"branch {branch_id!r}: requires paths must be non-empty strings")
        if isinstance(predicate, Mapping):
            if len(predicate) != 1:
                raise ValueError(
                    f"branch {branch_id!r}: predicate for {path!r} must be a scalar "
                    "or a single {op: value} object"
                )
            (op,) = predicate.keys()
            if op not in PREDICATE_OPS:
                raise ValueError(
                    f"branch {branch_id!r}: unknown predicate op {op!r} for {path!r}; "
                    f"expected one of {', '.join(PREDICATE_OPS)}"
                )


@dataclass
class Branch:
    """One intent in superposition. Validates on construction."""

    branch_id: str
    operation: str
    params: dict = field(default_factory=dict)
    priority: int = 1
    amplitude: float = 1.0
    quality: float = 1.0
    cost: float = 0.0
    requires: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        _validate_branch_fields(
            self.branch_id,
            self.operation,
            self.params,
            self.priority,
            self.amplitude,
            self.quality,
            self.cost,
            self.requires,
        )

    def to_dict(self) -> dict:
        return {
            "branch_id": self.branch_id,
            "operation": self.operation,
            "params": dict(self.params),
            "priority": self.priority,
            "amplitude": float(self.amplitude),
            "quality": float(self.quality),
            "cost": float(self.cost),
            "requires": dict(self.requires),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Branch":
        if not isinstance(data, Mapping):
            raise ValueError("branch must be an object")
        try:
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
        except KeyError as exc:
            raise ValueError(f"branch is missing required field {exc}") from exc


@dataclass
class Request:
    """A superposition request: 1..16 branches, a policy, and a work budget."""

    request_id: str
    branches: Sequence[Union[Branch, Mapping[str, Any]]]
    policy: str = "priority"
    budget: float = 20.0

    def __post_init__(self) -> None:
        if not isinstance(self.request_id, str) or not self.request_id:
            raise ValueError("request_id must be a non-empty string")
        if self.policy not in POLICIES:
            raise ValueError(
                f"policy must be one of {', '.join(POLICIES)}, got {self.policy!r}"
            )
        if not _is_number(self.budget) or float(self.budget) <= 0.0:
            raise ValueError("budget must be a number > 0")
        branches = [
            b if isinstance(b, Branch) else Branch.from_dict(b) for b in self.branches
        ]
        if not 1 <= len(branches) <= MAX_BRANCHES:
            raise ValueError(
                f"a request carries 1..{MAX_BRANCHES} branches, got {len(branches)}"
            )
        seen = set()
        for branch in branches:
            if branch.branch_id in seen:
                raise ValueError(f"duplicate branch_id {branch.branch_id!r}")
            seen.add(branch.branch_id)
        self.branches = branches

    def to_dict(self) -> dict:
        return {
            "request_id": self.request_id,
            "policy": self.policy,
            "budget": float(self.budget),
            "branches": [b.to_dict() for b in self.branches],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Request":
        if not isinstance(data, Mapping):
            raise ValueError("request must be an object")
        try:
            return cls(
                request_id=data["request_id"],
                branches=data["branches"],
                policy=data.get("policy", "priority"),
                budget=data.get("budget", 20.0),
            )
        except KeyError as exc:
            raise ValueError(f"request is missing required field {exc}") from exc


def make_branch(branch_id: str, operation: str, params: Optional[dict] = None,
                **kwargs: Any) -> dict:
    """Build (and validate) one branch dict for the wire format."""
    return Branch(branch_id, operation, params or {}, **kwargs).to_dict()


def make_request(request_id: str, branches: Sequence[Union[Branch, Mapping[str, Any]]],
                 policy: str = "priority", budget: float = 20.0) -> dict:
    """Build (and validate) one request dict for the wire format."""
    return Request(request_id, branches, policy=policy, budget=budget).to_dict()


def collapse(
    base_url: str,
    request: Union[Request, Mapping[str, Any]],
    state: Optional[Mapping[str, Any]] = None,
    *,
    timeout: float = 10.0,
    opener: Optional[Callable[..., Any]] = None,
) -> dict:
    """POST one superposition request to ``{base_url}/collapse``.

    Returns the collapse-result dict (status "collapsed" or "no_collapse").
    Raises ValueError for a locally invalid request, HttpError when the
    server answers non-2xx (its {"error": ...} message is preserved), and
    ClientError for transport failures or a malformed response.

    ``opener`` is a test seam: a callable with urlopen's shape,
    ``opener(http_request, timeout=...) -> response`` where the response
    supports ``read()`` and use as a context manager.
    """
    if isinstance(request, Request):
        payload = request.to_dict()
    elif isinstance(request, Mapping):
        Request.from_dict(request)  # local validation; send the dict as given
        payload = dict(request)
    else:
        raise ValueError("request must be a Request or a request dict")
    if state is not None:
        if not isinstance(state, Mapping):
            raise ValueError("state must be an object or None")
        payload["state"] = dict(state)

    url = base_url.rstrip("/") + "/collapse"
    http_request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    open_fn = opener if opener is not None else urllib.request.urlopen
    try:
        with open_fn(http_request, timeout=timeout) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace") if exc.fp is not None else ""
        message = body.strip() or exc.reason or "request failed"
        try:
            parsed = json.loads(body)
            if isinstance(parsed, dict) and isinstance(parsed.get("error"), str):
                message = parsed["error"]
        except (ValueError, TypeError):
            pass
        raise HttpError(exc.code, message, body) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise ClientError(f"could not reach {url}: {exc}") from exc

    try:
        result = json.loads(raw.decode("utf-8") if isinstance(raw, bytes) else raw)
    except (ValueError, UnicodeDecodeError) as exc:
        raise ClientError(f"server at {url} returned a non-JSON response") from exc
    if not isinstance(result, dict):
        raise ClientError(f"server at {url} returned JSON that is not an object")
    return result
