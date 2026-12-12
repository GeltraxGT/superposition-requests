"""HTTP server tests (CONTRACT.md slice A): round trip, 400, health."""

import json
import unittest
import urllib.error
import urllib.request

from superposition.server import SuperpositionServer


def contract_payload(**overrides):
    payload = {
        "request_id": "r1",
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
    payload.update(overrides)
    return payload


class ServerTestCase(unittest.TestCase):
    def setUp(self):
        self.server = SuperpositionServer(
            state={"seats": {"first": 0, "economy": 5}}
        ).start()
        self.addCleanup(self.server.stop)

    def get(self, path):
        with urllib.request.urlopen(self.server.base_url + path,
                                    timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    def post(self, path, payload):
        if isinstance(payload, (bytes, str)):
            data = payload.encode("utf-8") if isinstance(payload, str) else payload
        else:
            data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            self.server.base_url + path, data=data, method="POST",
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read().decode("utf-8"))


class TestHealthAndRouting(ServerTestCase):
    def test_health(self):
        status, body = self.get("/health")
        self.assertEqual(status, 200)
        self.assertEqual(body, {"status": "ok"})

    def test_unknown_path_404(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self.get("/nope")
        self.assertEqual(ctx.exception.code, 404)
        status, body = self.post("/nope", {})
        self.assertEqual(status, 404)
        self.assertIn("error", body)

    def test_ephemeral_port(self):
        self.assertGreater(self.server.port, 0)
        self.assertTrue(self.server.base_url.endswith(str(self.server.port)))


class TestCollapseRoundTrip(ServerTestCase):
    def test_round_trip_default_state_and_handler(self):
        status, body = self.post("/collapse", contract_payload())
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "collapsed")
        self.assertEqual(body["collapsed_branch_id"], "economy")
        # Default reserve_seat handler executed and decremented state.
        self.assertTrue(body["result"]["booked"])
        self.assertEqual(body["result"]["remaining"], 4)
        self.assertEqual(self.server.state["seats"]["economy"], 4)
        self.assertEqual(body["work"]["spent"], 3.0)

    def test_state_override_does_not_mutate_default(self):
        payload = contract_payload(
            state={"seats": {"first": 2, "economy": 5}})
        status, body = self.post("/collapse", payload)
        self.assertEqual(status, 200)
        self.assertEqual(body["collapsed_branch_id"], "first")
        self.assertEqual(self.server.state["seats"]["first"], 0)
        self.assertEqual(self.server.state["seats"]["economy"], 5)

    def test_no_collapse_is_200(self):
        payload = contract_payload(
            state={"seats": {"first": 0, "economy": 0}})
        status, body = self.post("/collapse", payload)
        self.assertEqual(status, 200)
        self.assertEqual(body["status"], "no_collapse")
        self.assertIsNone(body["collapsed_branch_id"])
        self.assertIsNone(body["result"])

    def test_unknown_operation_simulated(self):
        payload = contract_payload()
        for b in payload["branches"]:
            b["operation"] = "teleport"
            b["requires"] = {}
        status, body = self.post("/collapse", payload)
        self.assertEqual(status, 200)
        self.assertTrue(body["result"]["simulated"])


class TestBadRequests(ServerTestCase):
    def test_invalid_request_400(self):
        for payload in (
            contract_payload(policy="random"),
            contract_payload(budget=0),
            contract_payload(branches=[]),
            {"request_id": "r"},               # missing branches
            [1, 2, 3],                          # not an object
            contract_payload(state=[1, 2]),     # state not an object
        ):
            status, body = self.post("/collapse", payload)
            self.assertEqual(status, 400, payload)
            self.assertIn("error", body)
            self.assertIsInstance(body["error"], str)

    def test_malformed_json_400(self):
        status, body = self.post("/collapse", b"{not json")
        self.assertEqual(status, 400)
        self.assertIn("error", body)


class TestServerLifecycle(unittest.TestCase):
    def test_context_manager_and_custom_handler(self):
        calls = []

        def handler(params, state):
            calls.append(params)
            return {"done": True}

        with SuperpositionServer(
            state={}, handlers={"reserve_seat": handler}
        ) as server:
            payload = contract_payload()
            for b in payload["branches"]:
                b["requires"] = {}
            req = urllib.request.Request(
                server.base_url + "/collapse",
                data=json.dumps(payload).encode("utf-8"), method="POST",
                headers={"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(body["result"], {"done": True})
            self.assertEqual(len(calls), 1)  # only collapsed executes


if __name__ == "__main__":
    unittest.main()
