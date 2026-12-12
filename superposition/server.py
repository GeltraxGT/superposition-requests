"""HTTP server for Superposition Requests (CONTRACT.md, slice A).

POST /collapse  {request..., "state": {...} optional override}
                -> 200 collapse result (both statuses)
                -> 400 {"error": str} for an invalid request
GET  /health    -> 200 {"status": "ok"}

ThreadingHTTPServer, stdlib only.  The server holds a default state dict
and a handler registry; a per-request ``state`` override is deep-copied
and never mutates the default state.  Collapses against the default
state are serialised with a lock so handlers may mutate it safely.
"""

from __future__ import annotations

import copy
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, Mapping, Optional

from .collapse import Handler, collapse
from .model import Request

DEFAULT_STATE: Dict[str, Any] = {
    "seats": {"first": 0, "business": 2, "economy": 12},
    "rooms": {"suite": 1, "standard": 8},
}


def _reserve_seat(params: Dict[str, Any], state: Dict[str, Any]) -> Dict[str, Any]:
    seat_class = params.get("class", "economy")
    seats = state.setdefault("seats", {})
    remaining = seats.get(seat_class, 0)
    if isinstance(remaining, (int, float)) and remaining >= 1:
        seats[seat_class] = remaining - 1
        return {
            "operation": "reserve_seat",
            "params": copy.deepcopy(params),
            "booked": True,
            "remaining": seats[seat_class],
        }
    return {
        "operation": "reserve_seat",
        "params": copy.deepcopy(params),
        "booked": False,
        "remaining": remaining,
    }


def default_handlers() -> Dict[str, Handler]:
    return {"reserve_seat": _reserve_seat}


class SuperpositionServer:
    """A start()/stop() wrapper around ThreadingHTTPServer.

    ``port=0`` (the default) picks an ephemeral port; read the real one
    from ``.port`` / ``.base_url`` after ``start()``.
    """

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 0,
        state: Optional[Mapping[str, Any]] = None,
        handlers: Optional[Mapping[str, Handler]] = None,
    ) -> None:
        self.host = host
        self.state: Dict[str, Any] = copy.deepcopy(
            dict(state) if state is not None else DEFAULT_STATE
        )
        self.handlers: Dict[str, Handler] = (
            dict(handlers) if handlers is not None else default_handlers()
        )
        self._lock = threading.Lock()
        self._httpd = ThreadingHTTPServer((host, port), self._handler_class())
        self._httpd.daemon_threads = True
        self._thread: Optional[threading.Thread] = None

    @property
    def port(self) -> int:
        return int(self._httpd.server_address[1])

    @property
    def base_url(self) -> str:
        return "http://%s:%d" % (self.host, self.port)

    def register_handler(self, operation: str, handler: Handler) -> None:
        with self._lock:
            self.handlers[operation] = handler

    def start(self) -> "SuperpositionServer":
        if self._thread is not None:
            raise RuntimeError("server already started")
        self._thread = threading.Thread(
            target=self._httpd.serve_forever, name="superposition-server",
            daemon=True,
        )
        self._thread.start()
        return self

    def stop(self) -> None:
        if self._thread is None:
            return
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=5)
        self._thread = None

    def __enter__(self) -> "SuperpositionServer":
        return self.start()

    def __exit__(self, *exc: Any) -> None:
        self.stop()

    def collapse_payload(self, payload: Any) -> Dict[str, Any]:
        """Validate and collapse one POST body. Raises ValueError."""
        if not isinstance(payload, dict):
            raise ValueError("request body must be a JSON object")
        payload = dict(payload)
        state_override = payload.pop("state", None)
        request = Request.from_dict(payload)
        with self._lock:
            if state_override is None:
                # Default state: handlers may mutate it (e.g. booking a
                # seat decrements the count), serialised by the lock.
                return collapse(request, self.state, self.handlers)
            if not isinstance(state_override, dict):
                raise ValueError("state must be an object")
            return collapse(
                request, copy.deepcopy(state_override), self.handlers
            )

    def _handler_class(self):
        server = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:
                pass  # keep test output clean

            def _send_json(self, status: int, body: Dict[str, Any]) -> None:
                data = json.dumps(body).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:
                if self.path == "/health":
                    self._send_json(200, {"status": "ok"})
                else:
                    self._send_json(404, {"error": "not found: %s" % self.path})

            def do_POST(self) -> None:
                if self.path != "/collapse":
                    self._send_json(404, {"error": "not found: %s" % self.path})
                    return
                try:
                    length = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    length = 0
                raw = self.rfile.read(length) if length > 0 else b""
                try:
                    payload = json.loads(raw.decode("utf-8")) if raw else None
                except (ValueError, UnicodeDecodeError) as exc:
                    self._send_json(400, {"error": "invalid JSON: %s" % exc})
                    return
                try:
                    result = server.collapse_payload(payload)
                except ValueError as exc:
                    self._send_json(400, {"error": str(exc)})
                    return
                except Exception as exc:  # handler failure, not bad input
                    self._send_json(500, {"error": "handler error: %s" % exc})
                    return
                self._send_json(200, result)

        return Handler


def make_server(
    host: str = "127.0.0.1",
    port: int = 0,
    state: Optional[Mapping[str, Any]] = None,
    handlers: Optional[Mapping[str, Handler]] = None,
) -> SuperpositionServer:
    return SuperpositionServer(host=host, port=port, state=state, handlers=handlers)


def serve(host: str = "127.0.0.1", port: int = 8765) -> None:
    """Blocking serve loop for the CLI (slice B)."""
    server = SuperpositionServer(host=host, port=port).start()
    print("superposition-requests listening on %s" % server.base_url)
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        pass
    finally:
        server.stop()
