"""Slice B client tests: builders, validation, stub transport, stub server."""

import io
import json
import threading
import unittest
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from superposition.client import (
    Branch,
    ClientError,
    HttpError,
    Request,
    collapse,
    make_branch,
    make_request,
)


def sample_request_dict():
    return make_request(
        "r1",
        [
            make_branch("first", "reserve_seat", {"class": "first"}, priority=1,
                        amplitude=0.9, quality=1.0, cost=3.0,
                        requires={"seats.first": {">=": 1}}),
            make_branch("economy", "reserve_seat", {"class": "economy"}, priority=2,
                        amplitude=0.6, quality=0.55, cost=1.0,
                        requires={"seats.economy": {">=": 1}}),
        ],
        policy="priority",
        budget=20.0,
    )


class BuilderTests(unittest.TestCase):
    def test_branch_and_request_dict_shape(self):
        request = sample_request_dict()
        self.assertEqual(request["request_id"], "r1")
        self.assertEqual(request["policy"], "priority")
        self.assertEqual(request["budget"], 20.0)
        first = request["branches"][0]
        self.assertEqual(first["branch_id"], "first")
        self.assertEqual(first["params"], {"class": "first"})
        self.assertEqual(first["requires"], {"seats.first": {">=": 1}})

    def test_request_object_round_trip(self):
        request = Request.from_dict(sample_request_dict())
        self.assertEqual(request.to_dict(), sample_request_dict())
        self.assertIsInstance(request.branches[0], Branch)

    def test_defaults(self):
        branch = make_branch("only", "ping")
        self.assertEqual(branch["priority"], 1)
        self.assertEqual(branch["params"], {})
        self.assertEqual(branch["requires"], {})

    def test_branch_validation(self):
        bad = [
            dict(branch_id="", operation="op"),
            dict(branch_id="b", operation=""),
            dict(branch_id="b", operation="op", params=[]),
            dict(branch_id="b", operation="op", priority=0),
            dict(branch_id="b", operation="op", priority=1.5),
            dict(branch_id="b", operation="op", priority=True),
            dict(branch_id="b", operation="op", amplitude=1.1),
            dict(branch_id="b", operation="op", amplitude=-0.1),
            dict(branch_id="b", operation="op", quality=2.0),
            dict(branch_id="b", operation="op", cost=-1.0),
            dict(branch_id="b", operation="op", requires=[]),
            dict(branch_id="b", operation="op", requires={"x": {"~=": 1}}),
            dict(branch_id="b", operation="op", requires={"x": {">=": 1, "<=": 2}}),
        ]
        for kwargs in bad:
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValueError):
                    Branch(**kwargs)

    def test_scalar_and_in_predicates_are_valid(self):
        Branch("b", "op", requires={"mode": "auto", "tier": {"in": ["a", "b"]}})

    def test_request_validation(self):
        one = [make_branch("a", "op")]
        with self.assertRaises(ValueError):
            Request("r", [], policy="priority", budget=1.0)
        with self.assertRaises(ValueError):
            Request("r", [make_branch(f"b{i}", "op") for i in range(17)])
        with self.assertRaises(ValueError):  # duplicate branch_id
            Request("r", [make_branch("a", "op"), make_branch("a", "op")])
        with self.assertRaises(ValueError):
            Request("r", one, policy="random")
        with self.assertRaises(ValueError):
            Request("r", one, budget=0)
        with self.assertRaises(ValueError):
            Request("", one)
        with self.assertRaises(ValueError):
            Request.from_dict({"branches": one})  # missing request_id
        with self.assertRaises(ValueError):
            Request.from_dict({"request_id": "r"})  # missing branches
        with self.assertRaises(ValueError):
            Request.from_dict("not a dict")


class StubResponse:
    def __init__(self, payload):
        self._body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class CollapseTransportTests(unittest.TestCase):
    def test_collapse_posts_request_and_state(self):
        seen = {}

        def opener(http_request, timeout=None):
            seen["url"] = http_request.full_url
            seen["method"] = http_request.get_method()
            seen["body"] = json.loads(http_request.data.decode())
            seen["timeout"] = timeout
            return StubResponse({"status": "collapsed",
                                 "collapsed_branch_id": "economy"})

        result = collapse("http://example.test:9000/", sample_request_dict(),
                          state={"seats": {"first": 0, "economy": 3}},
                          timeout=5.0, opener=opener)
        self.assertEqual(result["collapsed_branch_id"], "economy")
        self.assertEqual(seen["url"], "http://example.test:9000/collapse")
        self.assertEqual(seen["method"], "POST")
        self.assertEqual(seen["timeout"], 5.0)
        self.assertEqual(seen["body"]["request_id"], "r1")
        self.assertEqual(seen["body"]["state"], {"seats": {"first": 0, "economy": 3}})

    def test_collapse_accepts_request_object_and_omits_state(self):
        seen = {}

        def opener(http_request, timeout=None):
            seen["body"] = json.loads(http_request.data.decode())
            return StubResponse({"status": "no_collapse",
                                 "collapsed_branch_id": None})

        request = Request.from_dict(sample_request_dict())
        result = collapse("http://example.test", request, opener=opener)
        self.assertEqual(result["status"], "no_collapse")
        self.assertNotIn("state", seen["body"])

    def test_invalid_request_fails_before_transport(self):
        def opener(http_request, timeout=None):  # pragma: no cover
            raise AssertionError("transport must not be called")

        with self.assertRaises(ValueError):
            collapse("http://example.test", {"request_id": "r", "branches": []},
                     opener=opener)
        with self.assertRaises(ValueError):
            collapse("http://example.test", "not a request", opener=opener)
        with self.assertRaises(ValueError):
            collapse("http://example.test", sample_request_dict(),
                     state="not a dict", opener=opener)

    def test_http_error_preserves_server_message(self):
        def opener(http_request, timeout=None):
            raise urllib.error.HTTPError(
                http_request.full_url, 400, "Bad Request", hdrs=None,
                fp=io.BytesIO(json.dumps({"error": "duplicate branch_id 'a'"}).encode()),
            )

        with self.assertRaises(HttpError) as ctx:
            collapse("http://example.test", sample_request_dict(), opener=opener)
        self.assertEqual(ctx.exception.status, 400)
        self.assertIn("duplicate branch_id", str(ctx.exception))

    def test_http_error_without_json_body(self):
        def opener(http_request, timeout=None):
            raise urllib.error.HTTPError(
                http_request.full_url, 500, "Server Error", hdrs=None,
                fp=io.BytesIO(b"boom"),
            )

        with self.assertRaises(HttpError) as ctx:
            collapse("http://example.test", sample_request_dict(), opener=opener)
        self.assertEqual(ctx.exception.status, 500)
        self.assertIn("boom", str(ctx.exception))

    def test_unreachable_server_is_client_error(self):
        def opener(http_request, timeout=None):
            raise urllib.error.URLError("connection refused")

        with self.assertRaises(ClientError) as ctx:
            collapse("http://example.test", sample_request_dict(), opener=opener)
        self.assertNotIsInstance(ctx.exception, HttpError)
        self.assertIn("could not reach", str(ctx.exception))

    def test_non_json_response_is_client_error(self):
        def opener(http_request, timeout=None):
            return StubResponse(b"<html>not json</html>")

        with self.assertRaises(ClientError):
            collapse("http://example.test", sample_request_dict(), opener=opener)

    def test_non_object_json_response_is_client_error(self):
        def opener(http_request, timeout=None):
            return StubResponse(b"[1, 2, 3]")

        with self.assertRaises(ClientError):
            collapse("http://example.test", sample_request_dict(), opener=opener)


class StubServerTests(unittest.TestCase):
    """One real HTTP round trip against a local stub of POST /collapse."""

    def test_round_trip(self):
        received = {}

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", 0))
                received["path"] = self.path
                received["body"] = json.loads(self.rfile.read(length).decode())
                payload = json.dumps({
                    "request_id": received["body"]["request_id"],
                    "status": "collapsed",
                    "policy": "priority",
                    "collapsed_branch_id": "economy",
                    "result": {"operation": "reserve_seat",
                               "params": {"class": "economy"}, "simulated": True},
                    "explanation": [],
                    "work": {"spent": 3.0, "wasted": 1.0,
                             "evaluated": 2, "pruned": 1},
                }).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base_url = f"http://127.0.0.1:{server.server_address[1]}"
            result = collapse(base_url, sample_request_dict(),
                              state={"seats": {"first": 0, "economy": 4}})
        finally:
            server.shutdown()
            server.server_close()
        self.assertEqual(received["path"], "/collapse")
        self.assertEqual(received["body"]["state"]["seats"]["economy"], 4)
        self.assertEqual(result["status"], "collapsed")
        self.assertEqual(result["work"]["wasted"], 1.0)


if __name__ == "__main__":
    unittest.main()
